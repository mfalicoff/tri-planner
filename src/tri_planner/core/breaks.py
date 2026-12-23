"""Days off ill or injured (`Settings.breaks`), and the gradual return after them: which sports are off on a day, how
much of the usual training a day of the return holds, which days take easy sessions only, and how much fitness the
break costs in the race estimate. Pure day maths: `planner.on_break` shapes a week's sessions by it, `plan.season` its
hours, `races.detrained` the thresholds. The rules and their sources are in docs/training-science.md ("Days off ill or
injured").

A break is a `TrainingBreak`: the kind, the sports out, the first day off and the first day back. The solver gets the
days as `off` and `gentle` (`week_rules.break_refusal`, a hard rule). The week a break starts in is planned from how it
was (`WeekEdits.paused`), and its hours, the ramp and moved tests are `plan.season`'s (`Week.paused`, `sized`). It is
started, ended, undone and moved on each week in `service.py` (`start_break`, `end_break`, `undo_break`,
`extend_break`). An other activity that isn't easy on the return's easy days is named on the card, with Skip and its
Undo, never taken off (`planner.not_easy_while_easing`, `service.skip_while_easing`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import date, timedelta

from .settings import Settings, TrainingBreak

# The return lasts as long as the break, from RETURN_MIN days (a day or two off) to RETURN_MAX.
RETURN_MIN = 2
RETURN_MAX = 28
# The share of the usual training in each week of the return, and in the whole return after a break shorter than
# SHORT_BREAK days.
RETURN_LEVELS = (0.5, 0.7, 0.8, 0.9)
SHORT_BREAK = 7
SHORT_LEVEL = 0.7
# While a break is on, sessions come off through the Sunday of the week after this one; it moves on every Monday.
OPEN_WEEKS = 2
# How far back a break can start.
MAX_BACK_DAYS = 28
# What the Week page says of an other activity that the days off take off.
OFF = "off while you're out"
# VO2max lost by days without training (Coyle 1984): straight lines between them, and no more after the last.
LOSS = ((0, 0.0), (21, 0.07), (56, 0.16))
# Each sport's threshold in Settings.
THRESHOLDS = {"swim": "swim_css_s_per_100m", "bike": "ftp_w", "run": "run_threshold_s_per_km"}
# A break this long starts the weeks after it from less than the training before it.
LONG_BREAK = 14


def horizon(today: date) -> date:
    """The last day a break still on takes sessions off: the Sunday of next week."""
    return today - timedelta(days=today.weekday()) + timedelta(days=7 * OPEN_WEEKS - 1)


def back(b: TrainingBreak) -> date:
    """The first day of training again: the day the athlete said, or while the break is on, the day the plan assumes."""
    return b.end or b.through + timedelta(days=1)


def days_off(settings: Settings, b: TrainingBreak) -> int:
    """How long the break was, in days. One that began before the last one's return was over goes on from it."""
    n = (back(b) - b.start).days
    for a in settings.breaks:
        if a.id == b.id or a.start >= b.start or not set(a.sports) & set(b.sports):
            continue
        if b.start < full_from(settings, a):
            n += days_off(settings, a)
    return n


def return_days(settings: Settings, b: TrainingBreak) -> int:
    return min(max(days_off(settings, b), RETURN_MIN), RETURN_MAX)


def full_from(settings: Settings, b: TrainingBreak) -> date:
    """The first day of the full plan again."""
    return back(b) + timedelta(days=return_days(settings, b))


def easy_until(settings: Settings, b: TrainingBreak) -> date:
    """The first day after the return's easy days: its first half, at least two days."""
    return back(b) + timedelta(days=max(RETURN_MIN, math.ceil(return_days(settings, b) / 2)))


def is_off(b: TrainingBreak, day: date) -> bool:
    """Whether the plan holds nothing that day. The days between a first day back already past and the day the athlete
    said so are off too: nothing was planned on them, and none of it is made up."""
    return b.start <= day < max(back(b), b.said or back(b))


def is_easy(settings: Settings, b: TrainingBreak, day: date) -> bool:
    return back(b) <= day < easy_until(settings, b) and not is_off(b, day)


def level(settings: Settings, b: TrainingBreak, day: date) -> float:
    """The share of the usual training a day holds in the break's sports: none while it is on, 1 before it and once
    the return is over."""
    if is_off(b, day):
        return 0.0
    if day < b.start or day >= full_from(settings, b):
        return 1.0
    if days_off(settings, b) < SHORT_BREAK:
        return SHORT_LEVEL
    return RETURN_LEVELS[(day - back(b)).days // 7]


def week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=i) for i in range(7)]


def touching(settings: Settings, monday: date) -> list[TrainingBreak]:
    """The breaks with a day off or a day of their return in the week starting ``monday``, in order."""
    last = monday + timedelta(days=6)
    return [b for b in settings.breaks if b.start <= last and full_from(settings, b) > monday]


def share(settings: Settings, monday: date, sport: str) -> float:
    """The share of a week's usual training in a sport that its days off and its return leave."""
    out = 1.0
    for b in touching(settings, monday):
        if sport in b.sports:
            out = min(out, sum(level(settings, b, d) for d in week_days(monday)) / 7)
    return out


def sports_off(settings: Settings, monday: date) -> dict[int, frozenset[str]]:
    """The sports off on each weekday of a week, for the solver (`ScheduleRequest.off`)."""
    return _by_day(settings, monday, lambda b, d: is_off(b, d))


def sports_easy(settings: Settings, monday: date) -> dict[int, frozenset[str]]:
    """The sports that are easy only on each weekday of a week (`ScheduleRequest.gentle`)."""
    return _by_day(settings, monday, lambda b, d: is_easy(settings, b, d))


def _by_day(settings: Settings, monday: date, on) -> dict[int, frozenset[str]]:
    out = {}
    found = touching(settings, monday)
    for i, day in enumerate(week_days(monday)):
        if sports := frozenset(s for b in found if on(b, day) for s in b.sports):
            out[i] = sports
    return out


def current(settings: Settings, today: date) -> TrainingBreak | None:
    """The latest break, while it is on or its return isn't over."""
    latest = max(settings.breaks, key=lambda b: b.start, default=None)
    if latest is None or (latest.end is not None and today >= full_from(settings, latest)):
        return None
    return latest


def trained(settings: Settings, monday: date, activities: Iterable[tuple[int, str]], today: date) -> bool:
    """Whether the athlete trained in a sport that is off, on a day off in this week: ``activities`` are the weekday
    and sport of what was done but not planned."""
    b = current(settings, today)
    return b is not None and any(is_off(b, monday + timedelta(days=d)) and sport in b.sports for d, sport in activities)


def _loss(days: float) -> float:
    for (d0, l0), (d1, l1) in zip(LOSS, LOSS[1:], strict=False):
        if days <= d1:
            return l0 + (l1 - l0) * (days - d0) / (d1 - d0)
    return LOSS[-1][1]


def loss(days: int) -> float:
    """The share of fitness a break of ``days`` costs; none counted under a week."""
    return _loss(days) if days >= SHORT_BREAK else 0.0


def deficit(settings: Settings, sport: str, day: date) -> float:
    """How far below the thresholds in Settings the athlete is likely to be on ``day`` in a sport, as a share: it
    grows over the break and comes back over as many days as the break took. None once the sport's own
    threshold was set again after it."""
    out = 0.0
    for b in settings.breaks:
        since = back(b)
        if sport not in b.sports or day <= b.start:
            continue
        if (updated := settings.threshold_dates.get(THRESHOLDS[sport])) is not None and updated >= since:
            continue
        n = days_off(settings, b)
        if day < since:
            out = max(out, loss(n - (since - day).days))
        else:
            out = max(out, loss(n) * max(0.0, 1 - (day - since).days / n))
    return out


def estimate_day(settings: Settings, today: date) -> date:
    """The day the race estimate counts fitness lost on: today, and from a week before the race, race day itself, so
    that Season and the race-day page agree on what the athlete starts with."""
    return settings.race_date if 0 <= (settings.race_date - today).days < 7 else today


def lost_load(settings: Settings, breaks: Iterable[TrainingBreak], monday: date) -> float:
    """What a long break of every endurance sport that ends in this week takes off the training the plan builds from."""
    ended = [b for b in breaks if monday <= back(b) < monday + timedelta(days=7) and whole(b)]
    return max((loss(n) for b in ended if (n := days_off(settings, b)) >= LONG_BREAK), default=0.0)


def whole(b: TrainingBreak) -> bool:
    """Whether every endurance sport is out."""
    return {"swim", "bike", "run"} <= set(b.sports)
