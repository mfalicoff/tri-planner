"""Is the aerobic base improving? Speed or power for each heartbeat on easy runs and rides over the season, and how much
heart rate drifts in long steady sessions (docs/training-science.md, "Aerobic efficiency and heart rate drift").

`read` takes from one recording what these measures need, once, and the reading is kept (`aerobic_page.py`). It holds
facts only, nothing that depends on Settings, so a new threshold changes which sessions count without reading a file
again; a new fact raises `VERSION`, and the files are read again in the background. `judge` says why a session doesn't
compare with the others, and `trend` what the ones that do say, in a sentence with its figure or not at all.

It informs only: nothing in the plan reads it. Pure.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import StrEnum

from ..core.settings import DistanceUnit, Settings
from ..core.zones import POWER_BOUNDS, RUN_PACE_BOUNDS, format_pace, run_pace_shown, run_pace_unit
from . import intensity, workout_stats
from .workout_stats import Recording

# Raise it when `read` finds something new or differently.
VERSION = 2
SPORTS = ("run", "bike")

# What compares. The figures and their backing are in docs/training-science.md; keep the two in step.
LONG_ENOUGH_S = 15 * 60  # moving, between the warm-up and the cool-down
LONG_STEADY_S = 45 * 60  # the same, for heart rate drift
STEADY = {"run": 0.10, "bike": 0.20}  # how much the minutes vary (`workout_stats.variation`)
EASY_OF_THRESHOLD_HR = 0.90  # easy is under this share of threshold heart rate
HR_KNOWN = 0.90  # the share of the seconds with a heart rate
HR_JUMP_BPM = 15  # from one minute to the next, at a steady effort: the sensor, or a long stop
HILLY_M_PER_KM = 10  # climbed or descended, whichever is more

# The trend: the last three weeks against the three weeks six weeks before them.
WINDOW_DAYS = 21
WEEKS_BACK = 6
MIN_SESSIONS = 3  # in each
MIN_CHANGE = 0.03
SCATTER = 2.5  # the change is also at least this many standard errors of the difference
SAME_HR_BPM = 3  # how far apart the two groups' average heart rates may be


@dataclass(frozen=True)
class Reading:
    """What one recording says between its warm-up and its cool-down; None for what it doesn't have."""

    seconds: int = 0  # moving
    output: float | None = None  # watts, or m/s
    hr: float | None = None
    per_beat: float | None = None  # metres a heartbeat, or watts per beat a minute
    variation: float | None = None
    drift: float | None = None
    hr_known: float = 0.0  # the share of the moving seconds with a heart rate
    hr_jump: float = 0.0  # the most the heart rate changed from one minute to the next
    hills: float | None = None  # metres climbed or descended, whichever is more, per km
    # The seconds at each effort, for the time done easy, moderate and hard (`intensity.facts`); swims have only this.
    effort: dict | None = None


def read(r: Recording, sport: str) -> Reading:
    start, end = workout_stats.middle(r)
    speed = r.speed[start:end] if r.speed else None
    moving = [
        i for i in range(end - start) if speed is None or speed[i] is None or speed[i] >= workout_stats.MOVING_SPEED
    ]
    heart = [r.hr[start + i] if r.hr else None for i in moving]
    known = [h for h in heart if h]
    minutes = [statistics.mean(m) for i in range(0, len(heart) - 59, 60) if (m := [h for h in heart[i : i + 60] if h])]
    return Reading(
        seconds=len(moving),
        output=workout_stats.mean_output(r, sport, start, end),
        hr=statistics.mean(known) if known else None,
        per_beat=workout_stats.per_beat_between(r, sport, start, end) if moving else None,
        variation=workout_stats.variation(r, sport, start, end),
        drift=workout_stats.drift(r, sport),
        hr_known=len(known) / len(moving) if moving else 0.0,
        hr_jump=max((abs(b - a) for a, b in zip(minutes, minutes[1:], strict=False)), default=0.0),
        hills=_hills(r, start, end),
        effort=intensity.facts(r, sport),
    )


def _hills(r: Recording, start: int, end: int) -> float | None:
    altitude = [a for a in (r.altitude or ())[start:end] if a is not None]
    metres = [d for d in (r.distance or ())[start:end] if d is not None]
    covered = metres[-1] - metres[0] if metres else sum(v or 0.0 for v in (r.speed or ())[start:end])
    if not altitude or covered < 1000:
        return None
    return max(workout_stats.climbed(altitude), workout_stats.climbed(altitude[::-1])) / (covered / 1000)


# Which sessions compare


class Why(StrEnum):
    """Why a session doesn't count, in the page's words after "Left out:"."""

    AFTER = "straight after another session"
    TREADMILL = "on a treadmill"
    NO_POWER = "without power"
    SHORT = "too short"
    HEART_RATE = "with patchy heart rate"
    UNEVEN = "uneven (intervals, stops)"
    HARD = "not easy"
    UNKNOWN_EFFORT = "with no threshold to tell easy from hard"
    NO_ALTITUDE = "without altitude, so hills aren’t known"
    HILLY = "hilly"
    HOT = "hot"
    PLACE = "in the other place"


# Shown on the chart as hollow dots; the rest aren't drawn.
MARKED = (Why.HILLY, Why.HOT)


@dataclass(frozen=True)
class Session:
    day: date
    sport: str
    reading: Reading
    minutes: int = 0  # the whole session
    name: str = ""
    href: str = ""
    indoors: bool = False
    after: bool = False  # it began within the hour after another one
    hot: bool = False
    weather_known: bool = False
    why: Why | None = None

    @property
    def counts(self) -> bool:
        return self.why is None


def easy(session: Session, settings: Settings, threshold_hr: float | None) -> bool | None:
    """Whether the average effort was easy: by heart rate against its threshold, else by pace or power against
    theirs (under zone 3); None without any."""
    r = session.reading
    if threshold_hr and r.hr:
        return r.hr < EASY_OF_THRESHOLD_HR * threshold_hr
    if session.sport == "bike" and settings.ftp_w and r.output:
        return r.output < POWER_BOUNDS[1] * settings.ftp_w
    if session.sport == "run" and settings.run_threshold_s_per_km and r.output:
        return 1000 / r.output > RUN_PACE_BOUNDS[1] * settings.run_threshold_s_per_km
    return None


def _unfit(s: Session, seconds: int) -> Why | None:
    """What rules a session out of both measures."""
    r = s.reading
    if s.after:
        return Why.AFTER
    if s.sport == "run" and s.indoors:
        return Why.TREADMILL
    if s.sport == "bike" and r.output is None:
        return Why.NO_POWER
    if r.seconds < seconds:
        return Why.SHORT
    if r.hr is None or r.per_beat is None or r.hr_known < HR_KNOWN or r.hr_jump > HR_JUMP_BPM:
        return Why.HEART_RATE
    return None


def _conditions(s: Session) -> Why | None:
    """Hills change a run's speed, not a ride's power."""
    if s.sport == "run" and s.reading.hills is None:
        return Why.NO_ALTITUDE
    if s.sport == "run" and s.reading.hills > HILLY_M_PER_KM:
        return Why.HILLY
    return Why.HOT if s.hot else None


def judge(s: Session, settings: Settings, threshold_hr: float | None) -> Why | None:
    """Why this session isn't in the trend; None when it is."""
    if why := _unfit(s, LONG_ENOUGH_S):
        return why
    if s.reading.variation is None or s.reading.variation > STEADY[s.sport]:
        return Why.UNEVEN
    if not (is_easy := easy(s, settings, threshold_hr)):
        return Why.UNKNOWN_EFFORT if is_easy is None else Why.HARD
    return _conditions(s)


def drifts(sessions: Sequence[Session]) -> list[Session]:
    """The long steady sessions whose heart rate drift means something, the latest first."""
    found = [s for s in sessions if s.reading.drift is not None and not _unfit(s, LONG_STEADY_S) and not _conditions(s)]
    return sorted(found, key=lambda s: s.day, reverse=True)


# What they say


class Verdict(StrEnum):
    BETTER = "better"
    SAME = "same"
    WORSE = "worse"
    NONE = "none"  # too few sessions, or they don't compare


@dataclass(frozen=True)
class Trend:
    verdict: Verdict
    title: str
    detail: str = ""


def windows(today: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """The recent three weeks and the earlier ones, first and last day each."""
    recent = today - timedelta(days=WINDOW_DAYS - 1), today
    back = timedelta(weeks=WEEKS_BACK)
    return recent, (recent[0] - back, recent[1] - back)


def _groups(sessions: Sequence[Session], today: date) -> tuple[list[Session], list[Session]]:
    counted = [s for s in sessions if s.counts]
    recent, earlier = ([s for s in counted if first <= s.day <= last] for first, last in windows(today))
    return recent, earlier


def one_place(sessions: Sequence[Session], today: date) -> list[Session]:
    """Rides compared in one place, indoors or outdoors, whichever has more to compare: a trainer's power, cooling and
    lack of wind aren't the road's. The other place's rides no longer count."""

    def enough(indoors: bool) -> tuple[int, int]:
        there = [s for s in sessions if s.indoors is indoors]
        recent, earlier = _groups(there, today)
        return min(len(recent), len(earlier), MIN_SESSIONS), sum(s.counts for s in there)

    kept = enough(True) > enough(False)
    return [s if not s.counts or s.indoors is kept else replace(s, why=Why.PLACE) for s in sessions]


def shown(sport: str, per_beat: float, hr: float, settings: Settings) -> float:
    """What each heartbeat buys as the athlete reads it: the pace (s per km or mile) or the watts at ``hr``."""
    if sport == "bike":
        return per_beat * hr
    return run_pace_shown(settings, 1000 / (per_beat * hr / 60))


def shown_text(sport: str, value: float, settings: Settings) -> str:
    return f"{round(value)} W" if sport == "bike" else f"{format_pace(value)} {run_pace_unit(settings)}"


def usual_hr(sessions: Sequence[Session]) -> int | None:
    """The heart rate the figures are given at: the counted sessions' own."""
    rates = [s.reading.hr for s in sessions if s.counts]
    return round(statistics.median(rates)) if rates else None


def _day(d: date) -> str:
    return f"{d:%b} {d.day}"


def trend(sport: str, sessions: Sequence[Session], today: date, settings: Settings) -> Trend:
    """What the counted sessions say about the last weeks against six weeks ago, and nothing when they can't."""
    noun = "rides" if sport == "bike" else "runs"
    whys = {s.why for s in sessions}
    if sport == "bike" and sessions and all(s.reading.output is None for s in sessions):
        return Trend(
            Verdict.NONE,
            "Rides can’t be compared without a power meter",
            "Speed on a bike depends on the wind, the hills and the road as much as on you.",
        )
    if Why.UNKNOWN_EFFORT in whys and not any(s.counts for s in sessions):
        return Trend(
            Verdict.NONE,
            f"The app can’t tell which {noun} were easy",
            "It needs your threshold heart rate, from Garmin or in Settings.",
        )
    recent, earlier = _groups(sessions, today)
    (since, _), (first, last) = windows(today)
    if min(len(recent), len(earlier)) < MIN_SESSIONS:
        return Trend(
            Verdict.NONE,
            f"Too few comparable {noun} to say yet",
            f"{len(recent)} since {_day(since)} and {len(earlier)} from {_day(first)} to {_day(last)}. "
            f"It takes {MIN_SESSIONS} in each.",
        )
    now_hr, then_hr = (statistics.mean(s.reading.hr for s in g) for g in (recent, earlier))
    if abs(now_hr - then_hr) > SAME_HR_BPM:
        return Trend(
            Verdict.NONE,
            f"Your easy {noun} were at different heart rates",
            f"{round(now_hr)} bpm lately against {round(then_hr)} six weeks ago, so they don’t compare.",
        )
    hr = round((now_hr + then_hr) / 2)
    now, then = ([s.reading.per_beat for s in g] for g in (recent, earlier))
    change = statistics.mean(now) / statistics.mean(then) - 1
    error = (statistics.variance(now) / len(now) + statistics.variance(then) / len(then)) ** 0.5 / statistics.mean(then)
    a, b = (shown(sport, statistics.mean(g), hr, settings) for g in (now, then))
    figures = (
        f"{shown_text(sport, a, settings)} against {shown_text(sport, b, settings)} at {hr} bpm, "
        f"from {len(recent)} recent and {len(earlier)} earlier easy {noun}."
    )
    if abs(change) < max(MIN_CHANGE, SCATTER * error):
        what = "power" if sport == "bike" else "pace"
        return Trend(
            Verdict.SAME,
            f"No clear change in your {what} at the same heart rate in {WEEKS_BACK} weeks",
            f"{figures} The difference is within what changes from day to day.",
        )
    better = change > 0
    if sport == "bike":
        title = f"You ride with {abs(round(a) - round(b))} W {'more' if better else 'less'}"
    else:
        unit = "mile" if settings.distance_unit is DistanceUnit.MILES else "km"
        title = f"You run {abs(round(a) - round(b))} s per {unit} {'faster' if better else 'slower'}"
    if not better:
        figures += " Tiredness, poor sleep or a new watch can do this too."
    return Trend(
        Verdict.BETTER if better else Verdict.WORSE,
        f"{title} at the same heart rate than {WEEKS_BACK} weeks ago",
        figures,
    )


def average_line(sessions: Sequence[Session]) -> list[tuple[date, float]]:
    """The average of the last three weeks' counted sessions on each of their days, from the third on."""
    counted = sorted((s for s in sessions if s.counts), key=lambda s: s.day)
    out = []
    for s in counted:
        last = [x.reading.per_beat for x in counted if s.day - timedelta(days=WINDOW_DAYS) < x.day <= s.day]
        if len(last) >= MIN_SESSIONS and (not out or out[-1][0] != s.day):
            out.append((s.day, statistics.mean(last)))
    return out
