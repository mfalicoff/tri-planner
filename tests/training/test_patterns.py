"""How key sessions went after short nights, low HRV, low readiness and too little carbohydrate (`patterns`,
`patterns_page`): the rule on invented sessions, how often it speaks for athletes with no pattern, and which night,
day and target each session is held to. Synthetic data only."""

import random
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

import pytest
from test_open_water import athlete as open_water_athlete
from test_open_water import main_weeks
from test_pace_check import SETTINGS, Season, hot

from tri_planner.core.settings import ThresholdRecord, TrainingBreak
from tri_planner.planning import open_water
from tri_planner.planning.activity import Activity, SessionLog
from tri_planner.planning.plan import sessions_for
from tri_planner.planning.planner import Change, ChangeKind, Rule
from tri_planner.planning.sessions import Intensity, Session, Sport
from tri_planner.planning.week_types import Placement, Schedule
from tri_planner.sources import health_import
from tri_planner.sources.health_import import NutritionDay
from tri_planner.storage.store import HealthDay
from tri_planner.training import readiness
from tri_planner.training.intervals import Interval, SetResult, Verdict
from tri_planner.training.patterns import Factor, KeySession, Said, by_chance, compare, reached
from tri_planner.web import patterns_page

START = date(2026, 1, 5)
SLEEP = Factor.SLEEP


def sessions(low: tuple[int, int], other: tuple[int, int], none=(0, 0), factor=SLEEP) -> list[KeySession]:
    """``(reached, judged)`` for each side, spread evenly over half a year in one sport; ``none`` without a result."""
    rows = [(True, i < low[0]) for i in range(low[1])] + [(False, i < other[0]) for i in range(other[1])]
    rows += [(True, None)] * none[0] + [(False, None)] * none[1]
    random.Random(1).shuffle(rows)
    return [
        KeySession(START + timedelta(days=170 * i // len(rows)), "run", ok, {factor: is_low})
        for i, (is_low, ok) in enumerate(rows)
    ]


# The rule


def test_a_clear_pattern_is_said_with_its_counts():
    c = compare(SLEEP, sessions((3, 15), (32, 38)))
    assert c.said is Said.PATTERN and c.worse
    assert (c.low.reached, c.low.judged, c.other.reached, c.other.judged) == (3, 15, 32, 38)
    better = compare(SLEEP, sessions((14, 15), (10, 38)))
    assert better.said is Said.PATTERN and not better.worse


def test_no_pattern_is_said_only_with_plenty_of_both():
    assert compare(SLEEP, sessions((15, 21), (30, 40))).said is Said.NO_DIFFERENCE
    assert compare(SLEEP, sessions((9, 12), (30, 40))).said is Said.UNCLEAR


def test_too_little_says_nothing_however_big_the_difference():
    assert compare(SLEEP, sessions((0, 7), (40, 40))).said is Said.TOO_FEW
    assert compare(SLEEP, sessions((40, 40), (0, 7))).said is Said.TOO_FEW
    assert compare(SLEEP, []).said is Said.NO_DATA


def test_the_issues_own_example_is_still_within_chance():
    """3 of 8 against 11 of 14 comes up by chance alone about 1 time in 7."""
    c = compare(SLEEP, sessions((3, 8), (11, 14)))
    assert c.said is Said.UNCLEAR


def test_days_with_nothing_known_count_for_neither_side():
    unknown = [replace(s, low={}) for s in sessions((0, 20), (0, 20))]
    assert compare(SLEEP, sessions((3, 15), (32, 38)) + unknown) == compare(SLEEP, sessions((3, 15), (32, 38)))


def test_a_side_with_many_more_missing_results_isnt_compared():
    assert compare(SLEEP, sessions((3, 15), (32, 38), none=(9, 0))).said is Said.UNEVEN
    assert compare(SLEEP, sessions((3, 15), (32, 38), none=(5, 12))).said is Said.PATTERN


def test_a_harder_sport_or_a_bad_stretch_isnt_a_pattern():
    """Short nights all fell in weeks when every session went badly: within those weeks nothing differs."""
    bad = [KeySession(START + timedelta(days=i), "run", False, {SLEEP: i % 4 != 0}) for i in range(40)]
    good = [KeySession(START + timedelta(days=120 + i), "run", True, {SLEEP: i % 4 == 0}) for i in range(40)]
    c = compare(SLEEP, bad + good)
    assert c.low.share < 0.3 and c.other.share > 0.7
    assert c.said is Said.NO_DIFFERENCE
    swims = [replace(s, sport="swim", day=START + timedelta(days=i)) for i, s in enumerate(good)]
    assert compare(SLEEP, bad + swims).said is Said.NO_DIFFERENCE


def test_the_chance_is_fishers_exact_test():
    """The tea-tasting table: 3 of 4 against 1 of 4 is 17/70 one-sided."""
    rows = [(True, True)] * 3 + [(True, False)] + [(False, True)] + [(False, False)] * 3
    chance, expected = by_chance(SLEEP, [KeySession(START, "run", ok, {SLEEP: low}) for low, ok in rows])
    assert chance == pytest.approx(2 * 17 / 70) and expected == 2


def athlete(rng: random.Random, drop: float = 0.0) -> list[KeySession]:
    """A year of key sessions. Short nights and results each come in good and bad weeks, but are unrelated unless
    ``drop``, the share of sessions a short night costs. The four factors overlap as in life."""
    out = []
    for week in range(52):
        tired, form = rng.gauss(0, 0.08), rng.gauss(0, 0.15)
        for day, sport, usual in ((1, "swim", 0.8), (3, "run", 0.65), (5, "bike", 0.7)):
            if week % 6 == 5 or rng.random() < 0.15:
                continue
            short = rng.random() < 0.18 + tired
            hrv = rng.random() < (0.35 if short else 0.13)
            low = {
                Factor.SLEEP: short,
                Factor.HRV: hrv,
                Factor.READINESS: short or hrv or rng.random() < 0.12,
                Factor.CARBS: rng.random() < 0.4,
            }
            ok = rng.random() < usual + form - drop * short
            out.append(KeySession(START + timedelta(days=7 * week + day), sport, ok, low))
    return out


def speaks(sessions: list[KeySession]) -> bool:
    return any(compare(f, sessions).said is Said.PATTERN for f in Factor)


def test_athletes_with_no_pattern_are_rarely_told_of_one():
    """The false alarms docs/training-science.md gives: over a year looked at once, and at any point during it."""
    rng = random.Random(674)
    at_the_end = ever = 0
    for _ in range(300):
        year = athlete(rng)
        at_the_end += speaks(year)
        ever += any(speaks([s for s in year if s.day < START + timedelta(weeks=w)]) for w in range(8, 53, 2))
    assert at_the_end <= 0.04 * 300
    assert ever <= 0.11 * 300


def test_a_large_real_effect_is_usually_found():
    rng = random.Random(674)
    found = sum(compare(SLEEP, athlete(rng, drop=0.5)).said is Said.PATTERN for _ in range(200))
    assert found >= 0.6 * 200


def test_harder_than_asked_reached_the_target_and_cut_short_didnt():
    def result(*verdicts):
        return SetResult(Sport.RUN, tuple(Interval(0, "", "", "", None, None, "", v) for v in verdicts))

    on, hard, easy, cut = Verdict.ON_TARGET, Verdict.TOO_HARD, Verdict.TOO_EASY, Verdict.CUT_SHORT
    assert reached(result(on, hard, hard, easy)) is True
    assert reached(result(on, on, easy, cut)) is False
    assert reached(result(on, on, on, Verdict.NOT_DONE)) is True
    assert reached(result()) is None


# Gathering: the night, the day before and the targets of each session

DAY = date(2027, 1, 12)


@pytest.fixture
def plan(tmp_path):
    season = Season(tmp_path)
    season.store.db.execute("pragma synchronous = off")  # two months of nights, each saved on its own
    return season


def night(plan, bad: dict[date, dict], missing=()) -> None:
    first = date(2026, 12, 1)
    for i in range((plan.day - first).days + 1):
        day = first + timedelta(days=i)
        if day in missing:
            continue
        usual = {"hrv_ms": 60 + 2 * (i % 2), "sleep_seconds": 7.5 * 3600, "sleep_score": 80, "resting_hr": 50}
        plan.store.save_health(HealthDay("garmin", day, **{**usual, "body_battery_high": 80, **bad.get(day, {})}))
    readiness.refresh(plan.store, first, plan.day)


def ate(plan, grams: dict[date, float | None]) -> None:
    rows = [NutritionDay("macrofactor", d, calories_kcal=2500, carbohydrate_g=g) for d, g in grams.items()]
    health_import.ensure_tables(plan.store)
    health_import.save_days(plan.store, rows, {r.day: set(health_import.FIELDS) for r in rows})


def read_laps(plan) -> None:
    from tri_planner.training import workout_stats

    for a in plan.store.activities():
        workout_stats.kept_laps(plan.store, a)


def gather(plan):
    read_laps(plan)
    return patterns_page.gather(plan.store, plan.store.settings(), plan.day)


def test_a_session_is_held_to_its_own_night_and_the_day_before(plan):
    plan.store.save_settings(plan.store.settings().model_copy(update={"body_weight_kg": 70}))
    plan.add(DAY, Sport.SWIM, 0)
    plan.add(DAY + timedelta(days=2), Sport.SWIM, 4)
    night(plan, {DAY: {"sleep_seconds": 5 * 3600}, DAY + timedelta(days=2): {"hrv_ms": 40}})
    ate(plan, {DAY - timedelta(days=1): 100, DAY: 900, DAY + timedelta(days=1): 900})
    first, second = gather(plan).sessions
    assert (first.day, first.sport, first.reached, second.reached) == (DAY, "swim", True, False)
    assert first.low == {Factor.SLEEP: True, Factor.HRV: False, Factor.READINESS: True, Factor.CARBS: True}
    assert second.low == {Factor.SLEEP: False, Factor.HRV: True, Factor.READINESS: True, Factor.CARBS: False}


def test_a_missing_night_is_unknown_not_the_night_before(plan):
    plan.add(DAY, Sport.SWIM, 0)
    night(plan, {DAY - timedelta(days=1): {"sleep_seconds": 4 * 3600}}, missing=(DAY,))
    ate(plan, {DAY - timedelta(days=1): None})
    (s,) = gather(plan).sessions
    assert s.low == {}


def move(plan, day: date, start: datetime, offset: int | None = None) -> None:
    (a,) = [a for a in plan.store.activities() if a.source_id == f"swim-{day}"]
    fit = plan.store.activity_fit(a.source, a.source_id)
    plan.store.save_activity(replace(a, start=start.astimezone(UTC), utc_offset_min=offset), fit)


def test_a_session_after_midnight_belongs_to_the_night_before_it(plan):
    plan.add(DAY, Sport.SWIM, 0)
    move(plan, DAY, datetime.combine(DAY, time(0, 30), SETTINGS.zone()))
    night(plan, {DAY: {"sleep_seconds": 4 * 3600}})
    (s,) = gather(plan).sessions
    assert s.low[SLEEP] is False


def test_the_day_is_the_one_where_the_athlete_was(plan):
    """20:00 in a zone 10 hours behind UTC is already the next day in UTC."""
    plan.add(DAY, Sport.SWIM, 0)
    move(plan, DAY, datetime.combine(DAY + timedelta(days=1), time(6), UTC), offset=-600)
    night(plan, {DAY: {"sleep_seconds": 5 * 3600}})
    (s,) = gather(plan).sessions
    assert s.day == DAY and s.low[SLEEP] is True


def test_no_garmin_no_nutrition_or_neither(plan):
    plan.add(DAY, Sport.SWIM, 0)
    p = (read_laps(plan), patterns_page.panel(plan.store, plan.day))[1]
    assert p.rows == [] and {r.title for r in p.waiting} == {"No data yet"}
    night(plan, {})
    assert [r.title for r in patterns_page.panel(plan.store, plan.day).waiting] == ["Too little yet"] * 3 + [
        "No data yet"
    ]


def test_nothing_is_shown_before_a_result(plan):
    assert patterns_page.panel(plan.store, plan.day) is None
    night(plan, {})
    assert patterns_page.panel(plan.store, plan.day) is None


def test_a_session_is_held_to_the_threshold_of_its_day(plan):
    """A swim on pace for the CSS of its day stays on pace once CSS gets faster."""
    plan.add(DAY, Sport.SWIM, 0)
    faster = {
        "swim_css_s_per_100m": 100,
        "threshold_history": [
            ThresholdRecord(day=DAY - timedelta(days=30), swim_css_s_per_100m=112, ftp_w=240),
            ThresholdRecord(day=DAY + timedelta(days=5), swim_css_s_per_100m=100, ftp_w=240),
        ],
    }
    settings = plan.store.settings()
    plan.store.save_settings(settings.model_copy(update=faster))
    assert [s.reached for s in gather(plan).sessions] == [True]
    late = faster["threshold_history"][1:]
    plan.store.save_settings(settings.model_copy(update=faster | {"threshold_history": late}))
    found = gather(plan)
    assert found.sessions == [] and found.old_targets == 1


def test_what_is_left_out(plan):
    days = [DAY + timedelta(days=i) for i in range(6)]
    plan.add(days[0], Sport.RUN, 0, indoor=False)
    hot(plan, days[0], Sport.RUN)
    plan.add(days[1], Sport.SWIM, 0, test=True)
    plan.add(days[2], Sport.SWIM, 0, type_key="open_water_swimming")
    plan.add(days[3], Sport.SWIM, 0)
    plan.add(days[3], Sport.BIKE, 0)  # the same day: one session a day
    plan.add(days[5], Sport.SWIM, 0)
    ill = TrainingBreak(kind="ill", start=days[4], through=days[4], end=days[5], sports=["swim", "bike", "run"])
    plan.store.save_settings(plan.store.settings().model_copy(update={"breaks": [ill]}))
    found = gather(plan)
    assert found.hot == 1
    assert [(s.day, s.reached) for s in found.sessions] == [(days[2], None), (days[3], True)]


def test_missed_logged_and_moved_sessions_have_no_result(plan):
    monday = DAY - timedelta(days=1)
    plan.add(monday, Sport.SWIM, 0)
    schedule = plan.schedules[monday]
    for i, name in ((1, "missed"), (2, "logged"), (4, "moved")):
        s = Session(name, Sport.RUN, "Tempo or hills", 60, Intensity.HARD, key=True)
        schedule.placements.append(Placement(s, i, "Morning", time(7), 60, True, False))
    plan.store.save_schedule(schedule)
    at = datetime.combine(monday + timedelta(days=2), time(7), UTC)
    plan.store.save_log(SessionLog(monday, "logged", "run", "Tempo", at, "done", 60, 5, at))
    edits = plan.store.edits(monday)
    edits.changes = [
        Change(rule=Rule.MISSED, kind=ChangeKind.RETRY, reason="", session="moved", weekday=3, start=time(7)),
        Change(rule=Rule.READINESS, kind=ChangeKind.EASIER, reason="", session="eased", weekday=5),
    ]
    plan.store.save_edits(monday, edits)
    found = gather(plan)
    assert [(s.day.weekday(), s.reached) for s in found.sessions] == [
        (0, True), (1, None), (2, None), (3, None), (4, None),
    ]  # fmt: skip
    assert found.eased == 1


def test_an_endurance_swim_in_open_water_isnt_a_hard_key_session(plan):
    """Done in open water, done in the pool after all, or missed: easy, so never counted, not even as missing."""
    settings = open_water_athlete()
    swims = [open_water.candidate(settings, w, sessions_for(settings, w)) for w in main_weeks(settings)]
    assert swims and all(swims)
    monday = DAY - timedelta(days=1)
    schedule = Schedule(monday, [], [], [], [], 0, True)
    for i, (s, kind) in enumerate(zip(swims, ("open_water_swimming", "lap_swimming", None), strict=False)):
        swim = replace(open_water.version(s, (), variant=i), id=f"open-{i}")
        assert swim.open_water
        schedule.placements.append(Placement(swim, i, "Morning", time(7), swim.minutes, False, False))
        if kind:
            start = datetime.combine(monday + timedelta(days=i), time(7), SETTINGS.zone()).astimezone(UTC)
            plan.store.save_activity(Activity("garmin", swim.id, "swim", kind, None, start, 3000.0, 2500.0, 130.0))
    hard = Session("hard", Sport.SWIM, "Threshold swim", 60, Intensity.HARD, key=True)
    schedule.placements.append(Placement(hard, 4, "Morning", time(7), 60, True, False))
    plan.store.save_schedule(schedule)
    # The week is read, for its hard swim; its open-water swims aren't in it.
    assert [(s.day, s.reached) for s in gather(plan).sessions] == [(monday + timedelta(days=4), None)]


# The page


def season_of(low: tuple[int, int], other: tuple[int, int], **kw) -> patterns_page.Gathered:
    return patterns_page.Gathered(sessions(low, other), **kw)


def test_the_health_page_says_the_pattern_and_that_it_isnt_a_cause(plan, monkeypatch):
    monkeypatch.setattr(patterns_page, "gather", lambda *a: season_of((3, 15), (32, 38), eased=2))
    with plan.client() as c:
        html = c.get("/health").text
    said = "After short or poor nights you reached your targets in 3 of 15 key sessions, against 32 of 38"
    assert said + " after other nights." in html
    assert "A pattern isn’t proof of a cause" in html
    assert "2 hard sessions the plan made easy for low readiness" in html


def test_the_health_page_with_plenty_and_no_difference_or_too_little(plan, monkeypatch):
    monkeypatch.setattr(patterns_page, "gather", lambda *a: season_of((15, 21), (30, 40)))
    with plan.client() as c:
        html = c.get("/health").text
        assert "No clear difference" in html and "proof of a cause" not in html
        monkeypatch.setattr(patterns_page, "gather", lambda *a: season_of((0, 5), (30, 40)))
        html = c.get("/health").text
        assert "Sleep: too little yet" in html and "It takes at least 8 of each." in html
        assert "0 of 5" not in html  # no results shown before they mean something
        assert "No clear difference" not in html
