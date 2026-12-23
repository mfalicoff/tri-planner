"""The thresholds in Settings: shown, read from the form or taken from a test week, and their history."""

from __future__ import annotations

from datetime import date, timedelta

from ..core.settings import (
    RECORDED_THRESHOLDS,
    THRESHOLDS,
    FieldError,
    Settings,
    threshold_update,
)
from ..core.zones import format_pace, parse_pace, run_pace_shown, run_pace_stored, run_pace_unit, swim_pace_text
from ..planning.plan import last_test_week
from ..planning.sessions import Week
from ..training import (
    threshold_tests,
)
from .words import join_words

NAMES = {
    "ftp_w": "FTP",
    "run_threshold_s_per_km": "run threshold",
    "swim_css_s_per_100m": "CSS",
    "threshold_hr": "threshold heart rate",
}


def threshold_fields(settings: Settings) -> dict[str, str]:
    """The Thresholds section's values as shown: watts, beats per minute, and paces as m:ss."""
    run = settings.run_threshold_s_per_km
    pool = settings.pool
    far, near = pool.test_distances
    return {
        "ftp": str(settings.ftp_w or ""),
        "threshold_hr": str(settings.threshold_hr or ""),
        "run_pace": format_pace(run_pace_shown(settings, run)) if run else "",
        "run_unit": run_pace_unit(settings),
        "css": format_pace(pool.pace_shown(settings.swim_css_s_per_100m)) if settings.swim_css_s_per_100m else "",
        "css_unit": pool.pace_unit,
        # The swim test's two time trials, and what their times' difference is divided by.
        "swim_far": pool.distance_text(far),
        "swim_near": pool.distance_text(near),
        "swim_per": f"{round(pool.exact(far - near) / 100, 2):g}",
    }


def thresholds_from_form(current: Settings, form, today: date) -> dict:
    """The Thresholds section. A form without it keeps the current thresholds; a changed threshold is dated today,
    and only that one.

    A pace left as it was shown keeps its exact stored value (the run pace may be shown in miles, the CSS per 100 yd).
    """
    if "thresholds_shown" not in form:
        return {}
    shown = threshold_fields(current)

    def number(name: str) -> int | None:
        text = str(form.get(name) or "").strip()
        if not text:
            return None
        if not text.isdigit():
            raise FieldError("Write FTP and threshold heart rate as whole numbers.", name)
        return int(text)

    def pace(name: str) -> int | None:
        try:
            return parse_pace(str(form.get(name) or "").strip())
        except ValueError as e:
            raise FieldError(str(e), name) from e

    run_text = str(form.get("run_pace") or "").strip()
    if run_text == shown["run_pace"]:
        run = current.run_threshold_s_per_km
    else:
        run = pace("run_pace")
        run = run_pace_stored(current, run) if run else None
    css_text = str(form.get("css") or "").strip()
    if css_text == shown["css"]:
        css = current.swim_css_s_per_100m
    else:
        css = pace("css")
        css = round(current.pool.pace_stored(css)) if css else None
    values = {
        "ftp_w": number("ftp"),
        "threshold_hr": number("threshold_hr"),
        "run_threshold_s_per_km": run,
        "swim_css_s_per_100m": swim_test_css(current, form) or css,
    }
    return values | threshold_update(current, values, today)


def swim_test_css(current: Settings, form) -> int | None:
    """The CSS from the swim test's two times typed under Swim CSS (over 400 and 200 m, or the pool's own distances),
    or None when neither is."""
    texts = {name: str(form.get(name) or "").strip() for name in ("swim_400", "swim_200")}
    if not any(texts.values()):
        return None
    pool = current.pool
    distances = pool.test_distances
    far, near = (pool.distance_text(d) for d in distances)
    times = {}
    for name, text in texts.items():
        if not text:
            raise FieldError(f"Type both swim test times, the {far} and the {near}.", name)
        try:
            times[name] = parse_pace(text)
        except ValueError:
            raise FieldError("Write the swim test times as m:ss, for example 7:05.", name) from None
    css = threshold_tests.css_from_times(times["swim_400"], times["swim_200"], distances)
    if css is None:
        raise FieldError(f"The {far} time should be slower than the {near} time.", "swim_400")
    return css


def test_results_view(settings: Settings, results: threshold_tests.ThresholdResults | None) -> dict | None:
    """The test results Settings offers to use: the week and the results in words ("FTP 252 W and run threshold
    4:41 /km"); None when there are none, or none that differ from the thresholds."""
    values = results.new_for(settings) if results else {}
    words = []
    if (ftp := values.get("ftp_w")) is not None:
        words.append(f"FTP {ftp} W")
    if (run := values.get("run_threshold_s_per_km")) is not None:
        words.append(f"run threshold {format_pace(run_pace_shown(settings, run))} {run_pace_unit(settings)}")
    if (css := values.get("swim_css_s_per_100m")) is not None:
        words.append(f"CSS {swim_pace_text(settings, css)}")
    if not results or not words:
        return None
    return {"week": results.week.number, "race": results.race, "words": join_words(words)}


def _test_week_of(weeks: list[Week], day: date) -> Week | None:
    """The test week a day is in, if it is in one."""
    week = last_test_week(weeks, day)
    return week if week is not None and day < week.start + timedelta(days=7) else None


def thresholds_test(settings: Settings, weeks: list[Week]) -> Week | None:
    """The test week the last swim, bike or run threshold to change was set in, if it was set in one."""
    days = [day for k in RECORDED_THRESHOLDS if getattr(settings, k) and (day := settings.threshold_dates.get(k))]
    return _test_week_of(weeks, max(days)) if days else None


def thresholds_note(settings: Settings, weeks: list[Week]) -> str:
    """Where the thresholds came from: "From week 11's tests", or the day they were set outside a test week. When they
    don't all come from the same place, each is named: "FTP and run threshold from week 11's tests; CSS set Feb 3"."""
    named: dict[str, list[str]] = {}
    shown = [k for k in THRESHOLDS if getattr(settings, k)]
    for k in shown:
        if (day := settings.threshold_dates.get(k)) is not None:
            week = _test_week_of(weeks, day)
            source = f"from week {week.number}'s tests" if week else f"set {day:%b} {day.day}"
            named.setdefault(source, []).append(NAMES[k])
    if any(len(names) == len(shown) for names in named.values()):
        note = next(iter(named))
    else:
        note = "; ".join(f"{join_words(names)} {source}" for source, names in named.items())
    return note[:1].upper() + note[1:]
