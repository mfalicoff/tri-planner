"""Daily readiness: green, yellow or red from last night's HRV, sleep, resting heart rate and this morning's body
battery, each against the athlete's own baseline, with the reason in words.

Garmin's own Training Readiness isn't in its Personal API, so the app scores readiness itself. The scoring is a
heuristic (docs/training-science.md, "Readiness"): a signal is either normal or clearly off; two signals clearly off
make the day red, one makes it yellow, none green. Missing data never counts as off, and a day with nothing to judge
has no readiness at all.

`assess` is a pure function of the health history. `refresh` stores each day's result after a sync, and `stored` and
`for_day` read it back for the Week page and the Today card. `normal_range`, `seven_day_baseline` and `usual_sleep`
are the baselines themselves; the Health page (`health.py`) shows them, so the two always agree.

`sleep_warnings` and `plan_note` are what the Today card says beside the level: a very short night, a very low sleep
score, a usual night that is itself short, and whether the plan was changed. They only inform: the scoring and the
rules that change the plan (`adaptation.py`) never read them.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from ..core.settings import ReadinessThresholds
from ..storage.store import HealthDay, Store

# The HRV baseline shown beside last night's value: the mean of the last 7 nights, last night included.
HRV_BASELINE_NIGHTS = 7
HRV_BASELINE_MIN = 3
# What the stored results were scored with; a change rescores every day.
THRESHOLDS_STATE = "readiness_thresholds"


class Level(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class SignalName(StrEnum):
    HRV = "hrv"
    SLEEP = "sleep"
    RESTING_HR = "resting_hr"
    BODY_BATTERY = "body_battery"


LABELS = {
    SignalName.HRV: "HRV",
    SignalName.SLEEP: "Sleep",
    SignalName.RESTING_HR: "Resting heart rate",
    SignalName.BODY_BATTERY: "Body battery",
}
# Why a signal is off, as the start of a sentence.
OFF_PHRASES = {
    SignalName.HRV: "HRV is below its normal range",
    SignalName.SLEEP: "Sleep was short",
    SignalName.RESTING_HR: "Resting heart rate is up",
    SignalName.BODY_BATTERY: "Body battery is low",
}
TITLES = {
    Level.GREEN: "Green: ready to train",
    Level.YELLOW: "Yellow: take it a little easier",
    Level.RED: "Red: recover today",
}
ORDER = tuple(SignalName)
NORMAL_ORDER = (SignalName.SLEEP, SignalName.HRV, SignalName.RESTING_HR, SignalName.BODY_BATTERY)


@dataclass(frozen=True)
class Signal:
    """One signal for one day. ``value`` is last night's (HRV in ms, sleep in seconds, resting heart rate in bpm)
    or this morning's body battery; None when the source sent nothing.

    ``baseline`` is what the value is shown against: HRV's 7-night mean, the usual night's sleep, the resting heart
    rate baseline; None for body battery, or while there isn't enough history. ``low`` and ``high`` are HRV's normal
    range. ``judged`` is whether the value could be compared at all; ``off`` whether it is clearly off.
    """

    name: SignalName
    value: float | None
    baseline: float | None = None
    low: float | None = None
    high: float | None = None
    judged: bool = False
    off: bool = False

    @property
    def label(self) -> str:
        return LABELS[self.name]

    @property
    def text(self) -> str:
        """The value against its baseline, as the Today card lists it: "61 ms · normal 55–72"."""
        if self.value is None:
            return "No data"
        if self.name is SignalName.HRV:
            head = f"{round(self.value)} ms"
            tail = f"normal {round(self.low)}–{round(self.high)}" if self.low is not None else None
        elif self.name is SignalName.SLEEP:
            head = _sleep(self.value, minutes_word=True)
            tail = f"usual {_sleep(self.baseline)}" if self.baseline is not None else None
        elif self.name is SignalName.RESTING_HR:
            head = f"{round(self.value)} bpm"
            tail = f"baseline {round(self.baseline)}" if self.baseline is not None else None
        else:
            return f"{round(self.value)} this morning"
        return f"{head} · {tail}" if tail else f"{head} · building a baseline"

    def as_dict(self) -> dict:
        return {
            "name": self.name.value,
            "value": self.value,
            "baseline": self.baseline,
            "low": self.low,
            "high": self.high,
            "judged": self.judged,
            "off": self.off,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Signal:
        return cls(
            SignalName(d["name"]), d["value"], d["baseline"], d["low"], d["high"], bool(d["judged"]), bool(d["off"])
        )


@dataclass(frozen=True)
class Readiness:
    """One day's readiness. ``level`` is None when no signal could be judged."""

    day: date
    level: Level | None
    signals: tuple[Signal, ...]

    @property
    def off(self) -> list[Signal]:
        return [s for s in self.signals if s.off]

    @property
    def title(self) -> str | None:
        return TITLES[self.level] if self.level else None

    @property
    def reason(self) -> str | None:
        """One sentence: what is off, or that everything judged is normal."""
        if self.level is None:
            return None
        off = self.off
        if not off:
            # As the design says it: "Sleep, HRV and resting heart rate are all normal." Body battery, Garmin's
            # estimate from the others, is named only when nothing else could be judged.
            judged = sorted((s for s in self.signals if s.judged), key=lambda s: NORMAL_ORDER.index(s.name))
            names = [s.label for s in judged if s.name is not SignalName.BODY_BATTERY] or [s.label for s in judged]
            names = [names[0], *(_lower(n) for n in names[1:])]
            if len(names) == 1:
                return f"{names[0]} is normal."
            return f"{', '.join(names[:-1])} and {names[-1]} are all normal."
        phrases = [OFF_PHRASES[s.name] for s in off]
        if len(off) == 1:
            others = sum(1 for s in self.signals if s.judged and not s.off)
            return f"{phrases[0]}." + (" Your other signals are normal." if others else "")
        phrases = [phrases[0], *(_lower(p) for p in phrases[1:])]
        return f"{', '.join(phrases[:-1])} and {phrases[-1]}."

    @property
    def ordered(self) -> list[Signal]:
        """The signals as the Today card lists them: those clearly off first."""
        return sorted(self.signals, key=lambda s: (not s.off, ORDER.index(s.name)))

    def signal(self, name: SignalName) -> Signal:
        return next(s for s in self.signals if s.name is name)

    def as_dict(self) -> dict:
        return {
            "day": self.day.isoformat(),
            "level": self.level.value if self.level else None,
            "signals": [s.as_dict() for s in self.signals],
        }

    @classmethod
    def from_dict(cls, d: dict) -> Readiness:
        level = Level(d["level"]) if d["level"] else None
        return cls(date.fromisoformat(d["day"]), level, tuple(Signal.from_dict(s) for s in d["signals"]))


# Scoring


@dataclass(frozen=True)
class _Night:
    hrv: float | None = None
    sleep: float | None = None
    resting_hr: float | None = None
    body_battery: float | None = None


def _nights(history: Iterable[HealthDay]) -> dict[date, _Night]:
    """One row per day; with several sources, the first that sent a field wins."""
    nights: dict[date, _Night] = {}
    for h in history:
        n = nights.get(h.day, _Night())
        nights[h.day] = _Night(
            hrv=n.hrv if n.hrv is not None else h.hrv_ms,
            sleep=n.sleep if n.sleep is not None else h.sleep_seconds,
            resting_hr=n.resting_hr if n.resting_hr is not None else h.resting_hr,
            # Body battery peaks on waking, so the day's highest is the morning value.
            body_battery=n.body_battery if n.body_battery is not None else h.body_battery_high,
        )
    return nights


def assess(day: date, history: Sequence[HealthDay], t: ReadinessThresholds | None = None) -> Readiness:
    """Readiness for ``day`` from the health history (any order, any days). Baselines use the nights before it."""
    return _assess(day, _nights(history), t or ReadinessThresholds())


def _assess(day: date, nights: dict[date, _Night], t: ReadinessThresholds) -> Readiness:
    tonight = nights.get(day, _Night())
    window = [nights[d] for i in range(1, t.baseline_days + 1) if (d := day - timedelta(days=i)) in nights]

    def past(field: str) -> list[float]:
        values = [getattr(n, field) for n in window]
        return [float(v) for v in values if v is not None]

    signals = (
        _hrv(day, tonight.hrv, past("hrv"), nights, t),
        _sleep_signal(tonight.sleep, past("sleep"), t),
        _resting_hr(tonight.resting_hr, past("resting_hr"), t),
        _body_battery(tonight.body_battery, t),
    )
    level = None
    if any(s.judged for s in signals):
        off = sum(s.off for s in signals)
        level = Level.RED if off >= 2 else Level.YELLOW if off == 1 else Level.GREEN
    return Readiness(day, level, signals)


# The baselines, shared with the Health page


def window(day: date, t: ReadinessThresholds) -> tuple[date, date]:
    """The days a baseline for ``day`` looks back over: the ``baseline_days`` before it, not the day itself."""
    return day - timedelta(days=t.baseline_days), day - timedelta(days=1)


def normal_range(past: Sequence[float], t: ReadinessThresholds) -> tuple[float, float] | None:
    """The athlete's normal range from the values in the window: the mean, give or take ``hrv_sd`` standard
    deviations. None until there are ``min_nights`` values. Readiness judges HRV against it."""
    if len(past) < max(t.min_nights, 2):
        return None
    mean, sd = statistics.fmean(past), statistics.stdev(past)
    return mean - t.hrv_sd * sd, mean + t.hrv_sd * sd


def seven_day_baseline(by_day: dict[date, float], day: date, minimum: int = HRV_BASELINE_MIN) -> float | None:
    """The mean of the last 7 days that have a value, ``day`` included: HRV's baseline. None under ``minimum``."""
    week = [v for i in range(HRV_BASELINE_NIGHTS) if (v := by_day.get(day - timedelta(days=i))) is not None]
    return statistics.fmean(week) if week and len(week) >= minimum else None


def usual_sleep(past: Sequence[float], t: ReadinessThresholds) -> float | None:
    """The usual night (the median, in seconds) once there are ``min_nights`` nights."""
    return statistics.median(past) if len(past) >= t.min_nights else None


def _hrv(day: date, value, past: list[float], nights: dict[date, _Night], t: ReadinessThresholds) -> Signal:
    if value is None:
        return Signal(SignalName.HRV, None)
    baseline = seven_day_baseline({d: n.hrv for d, n in nights.items() if n.hrv}, day)
    span = normal_range(past, t)
    if span is None:
        return Signal(SignalName.HRV, value, baseline)
    low, high = span
    return Signal(SignalName.HRV, value, baseline, low, high, judged=True, off=value < low)


def _sleep_signal(value, past: list[float], t: ReadinessThresholds) -> Signal:
    if value is None:
        return Signal(SignalName.SLEEP, None)
    usual = usual_sleep(past, t)
    if usual is None:
        return Signal(SignalName.SLEEP, value)
    return Signal(SignalName.SLEEP, value, usual, judged=True, off=value < usual - t.sleep_short_minutes * 60)


def _resting_hr(value, past: list[float], t: ReadinessThresholds) -> Signal:
    if value is None:
        return Signal(SignalName.RESTING_HR, None)
    if len(past) < t.min_nights:
        return Signal(SignalName.RESTING_HR, value)
    baseline = statistics.fmean(past)
    return Signal(SignalName.RESTING_HR, value, baseline, judged=True, off=value >= baseline + t.resting_hr_up_bpm)


def _body_battery(value, t: ReadinessThresholds) -> Signal:
    if value is None:
        return Signal(SignalName.BODY_BATTERY, None)
    return Signal(SignalName.BODY_BATTERY, value, judged=True, off=value < t.body_battery_low)


# Warnings: information for the athlete, never a change to the level or the plan


@dataclass(frozen=True)
class SleepWarning:
    title: str
    text: str
    # About last night, so it bears on today's sessions; a usual night that is short doesn't.
    last_night: bool = True


def sleep_warnings(r: Readiness, sleep_score: int | None, t: ReadinessThresholds | None = None) -> list[SleepWarning]:
    """What to say about the day's sleep beyond its level. Nothing without last night's data."""
    t = t or ReadinessThresholds()
    sleep = next((s for s in r.signals if s.name is SignalName.SLEEP), Signal(SignalName.SLEEP, None))
    slept, usual = sleep.value or None, sleep.baseline
    out = []
    under = usual - slept if slept and usual else 0
    if slept and (under >= t.very_short_night_minutes * 60 or slept < t.very_short_night_hours * 3600):
        text = f"You slept {_sleep(slept, minutes_word=True)}"
        if usual and under >= 60:
            text += f", {_sleep(under, minutes_word=True)} under your usual {_sleep(usual)}"
        out.append(SleepWarning("Very short night", f"{text}."))
    elif sleep_score and sleep_score < t.sleep_score_low:
        length = f", over {_sleep(slept, minutes_word=True)} of sleep" if slept else ""
        out.append(SleepWarning("Poor sleep quality", f"Garmin scored last night {sleep_score} out of 100{length}."))
    if slept and usual and usual < t.usual_sleep_low_hours * 3600:
        text = (
            f"Your usual night is {_sleep(usual, minutes_word=True)}; adults are advised to get 7 hours or more. "
            "Readiness compares you with your own usual, so it doesn't count this, and the plan doesn't change for it."
        )
        out.append(SleepWarning("You usually sleep too little", text, last_night=False))
    return out


def bad_night(r: Readiness, sleep_score: int | None, t: ReadinessThresholds | None = None) -> bool | None:
    """Whether last night was much shorter than usual, very short or poorly scored. None when nothing says."""
    if any(w.last_night for w in sleep_warnings(r, sleep_score, t)):
        return True
    sleep = next((s for s in r.signals if s.name is SignalName.SLEEP and s.judged), None)
    return sleep.off if sleep is not None else None


@dataclass(frozen=True)
class HardSession:
    """A hard session still ahead today, for `plan_note`."""

    name: str
    test: bool = False


def plan_note(level: Level, bad_night: bool, eased: bool, hard: Sequence[HardSession]) -> str | None:
    """Whether readiness changed today's plan, and what the athlete could do. For a yellow day or a bad night.

    ``eased`` is whether the low readiness rule changed today (and wasn't undone); ``hard`` what is still hard.
    """
    if not bad_night and (level is not Level.YELLOW or eased):
        return None
    parts = [
        "Low readiness already changed today's plan." if eased else "Your plan has not been changed.",
    ]
    if hard:
        names = ", ".join(_lower(h.name) for h in hard)
        parts.append(
            f"Today's hard session is still on: {names}."
            if len(hard) == 1
            else f"Today's hard sessions are still on: {names}."
        )
        if bad_night and any(h.test for h in hard):
            parts.append("A test done tired reads low, so moving it to another day is sensible. It's your call.")
        elif bad_night:
            parts.append(
                "After a night like this, doing it easy or moving it to another day is sensible. It's your call."
            )
        else:
            parts.append("Easing it is your call.")
    elif bad_night:
        parts.append("Keep today easy, and stop early if you feel worse than usual.")
    return " ".join(parts)


# Storage


def refresh(store: Store, start: date, end: date) -> None:
    """Score and store every day from ``start`` to ``end``. The first time, and after the thresholds change, every
    day with health data is scored again."""
    t = store.settings().readiness
    history = store.health()
    if not history:
        return
    key = t.model_dump_json()
    if store.state(THRESHOLDS_STATE) != key or not store.has_readiness():
        start = min(start, history[0].day)
    nights = _nights(history)
    day = start
    while day <= end:
        r = _assess(day, nights, t)
        store.save_readiness(day, r.level.value if r.level else None, json.dumps(r.as_dict()))
        day += timedelta(days=1)
    store.set_state(THRESHOLDS_STATE, key)


def stored(store: Store, first: date, last: date) -> dict[date, Readiness]:
    """The stored readiness for each day from ``first`` to ``last`` that has one."""
    out = {}
    for day, text in store.readiness_between(first, last).items():
        r = Readiness.from_dict(json.loads(text))
        if r.level is not None:
            out[day] = r
    return out


def for_day(store: Store, day: date) -> Readiness | None:
    """The day's readiness for the Today card: its level, title, reason and signals."""
    return stored(store, day, day).get(day)


def sleep_score(store: Store, day: date) -> int | None:
    """The night's Garmin sleep score (0-100), from the first source that sent one."""
    return next((h.sleep_score for h in store.health() if h.day == day and h.sleep_score is not None), None)


# Wording


def _lower(text: str) -> str:
    return text if text.startswith("HRV") else text[0].lower() + text[1:]


def _sleep(seconds: float, minutes_word: bool = False) -> str:
    total = round(seconds / 60)
    h, m = divmod(total, 60)
    return f"{h} h {m:02d}" + (" min" if minutes_word else "")
