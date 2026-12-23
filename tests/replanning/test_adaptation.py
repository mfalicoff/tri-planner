"""Rules that change the plan (synthetic data only): missed sessions, readiness, fatigue, ramp, under-fuelling."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules, assert_retry_rules
from signin import sign_in
from test_nutrition import add_days, four_weeks

from tri_planner.core.settings import AdaptationThresholds, Location, Settings
from tri_planner.planning import conditions
from tri_planner.planning.activity import Activity
from tri_planner.planning.actuals import Status
from tri_planner.planning.plan import season, week_for
from tri_planner.planning.planner import BlockedTime, ChangeKind, Keep, Rule, WeekEdits, day_before, plan_week
from tri_planner.planning.sessions import Sport
from tri_planner.planning.week_types import Pin
from tri_planner.replanning import adaptation
from tri_planner.replanning.adaptation import Signals, evaluate
from tri_planner.replanning.service import adapt, ensure_solved, solve_week, undo
from tri_planner.sources import weather
from tri_planner.storage.store import Store
from tri_planner.training import nutrition as n
from tri_planner.training.matching import match_week, tracked_by_sport
from tri_planner.training.readiness import Level, Readiness, Signal, SignalName
from tri_planner.web.app import create_app


def a_week(settings: Settings, index: int = 6):
    return season(settings)[index]


def applied(edits: WeekEdits, actions, monday: date) -> WeekEdits:
    edits.changes.extend(a.change for a in actions if a.week_start == monday)
    return edits


def quiet(today: date, **kw) -> Signals:
    return Signals(today, kw.pop("readiness", {}), **kw)


def same_past(before, after, first_open: int) -> None:
    """Rules never touch a day that is over."""
    old = {
        (p.session.id, p.session.name, p.day, p.window, p.start, p.minutes)
        for p in before.placements
        if p.day < first_open
    }
    new = {
        (p.session.id, p.session.name, p.day, p.window, p.start, p.minutes)
        for p in after.placements
        if p.day < first_open
    }
    assert old == new


# Missed sessions


def missed_week(settings: Settings):
    """A week solved, then looked at on Friday with nothing synced since Monday: every session to Thursday missed."""
    week = a_week(settings)
    first = plan_week(settings, week)
    friday = week.start + timedelta(days=4)
    actuals = match_week(first, [], UTC, friday, week.start)
    return week, first, friday, actuals


def test_a_missed_key_session_moves_into_the_open_days(settings):
    week, first, friday, actuals = missed_week(settings)
    key_missed = {p.session.id for p in first.placements if p.session.key and p.day < 4}
    assert key_missed, "the week needs a key session early on"
    actions = evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(friday))
    retries = [a.change for a in actions if a.change.kind is ChangeKind.RETRY]
    # Only key sessions move; other missed sessions stay missed.
    assert {c.session for c in retries} == key_missed
    assert all(c.rule is Rule.MISSED and c.reason == "It was missed." for c in retries)

    edits = applied(WeekEdits(), actions, week.start)
    second = plan_week(settings, week, edits, last_solve=first, today=friday, actuals=actuals)
    assert_hard_rules(settings, second)
    placed = {p.session.id: p for p in second.placements}
    for sid in key_missed:
        # Moved to an open day, or still where it was missed when nothing fits: never lost.
        assert placed[sid].day >= 4 or (placed[sid].day, placed[sid].window, placed[sid].start) == next(
            (p.day, p.window, p.start) for p in first.placements if p.session.id == sid
        )
    rest = [p for p in second.placements if p.day < 4]
    assert all(p.session.id not in key_missed or p.day < 4 for p in rest)
    old = {
        p.session.id: (p.day, p.window, p.start)
        for p in first.placements
        if p.day < 4 and p.session.id not in key_missed
    }
    assert old == {p.session.id: (p.day, p.window, p.start) for p in rest if p.session.id not in key_missed}

    rows = adaptation.rows(week, second, edits, conditions.reason_icon)
    moved = [r for r in rows if " moved to " in r.what]
    dropped = [r for r in rows if r.what.endswith(" dropped")]
    assert len(moved) + len(dropped) == len(key_missed) and moved
    assert all(r.undo and r.why == "It was missed." and r.icon == "refresh" for r in moved)
    assert all(r.undo is None and r.why in (adaptation.DROPPED, adaptation.DROPPED_HARD) for r in dropped)


def test_a_session_that_no_window_fits_stays_missed():
    # Every window from Friday on is blocked: the missed key session can't move.
    settings = Settings()
    week, first, friday, actuals = missed_week(settings)
    key = next(p for p in first.placements if p.session.key and p.day < 4)
    edits = WeekEdits()
    edits.blocked = [BlockedTime(weekday=d, start=w.start, end=w.end) for d in range(4, 7) for w in settings.windows(d)]
    actions = evaluate(settings, week, first, actuals, edits, None, None, quiet(friday))
    applied(edits, actions, week.start)
    second = plan_week(settings, week, edits, last_solve=first, today=friday, actuals=actuals)
    back = next(p for p in second.placements if p.session.id == key.session.id)
    assert (back.day, back.window, back.start) == (key.day, key.window, key.start)
    assert key.session not in second.dropped
    day = (week.start + timedelta(days=key.day)).strftime("%A")
    name = adaptation._lower(key.session.name)
    rows = adaptation.rows(week, second, edits, conditions.reason_icon)
    row = next(r for r in rows if r.what == f"{day}: {name} dropped")
    assert row.undo is None and row.icon == "x"


def test_undoing_a_move_puts_the_session_back_where_it_was_missed(settings):
    week, first, friday, actuals = missed_week(settings)
    edits = applied(
        WeekEdits(), evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(friday)), week.start
    )
    second = plan_week(settings, week, edits, last_solve=first, today=friday, actuals=actuals)
    change = next(c for c in edits.changes if c.kind is ChangeKind.RETRY)
    change.undone = True
    edits.keep_session(
        Keep(
            session=change.session,
            weekday=change.weekday,
            window=change.window,
            start=change.start,
            indoor=change.indoor,
        )
    )
    actuals2 = match_week(second, [], UTC, friday, week.start)
    third = plan_week(settings, week, edits, last_solve=second, today=friday, actuals=actuals2)
    back = next(p for p in third.placements if p.session.id == change.session)
    assert (back.day, back.window, back.start) == (change.weekday, change.window, change.start)
    assert_hard_rules(settings, third)
    # The rule doesn't act again on an undone change.
    again = evaluate(
        settings, week, third, match_week(third, [], UTC, friday, week.start), edits, None, None, quiet(friday)
    )
    assert not [a for a in again if a.change.session == change.session]


# Per-sport tracking


def test_each_sport_is_tracked_from_the_first_day_a_source_covers_it():
    first = {
        ("macrofactor", "strength"): date(2026, 10, 1),  # a workout log: strength only
        ("garmin", "run"): date(2027, 1, 20),  # a watch: every sport from its first activity
        ("garmin", "other"): date(2027, 1, 13),
    }
    tracked = tracked_by_sport(first)
    assert tracked["strength"] == date(2026, 10, 1)
    assert tracked["swim"] == tracked["bike"] == tracked["run"] == tracked["other"] == date(2027, 1, 13)
    assert tracked_by_sport({("macrofactor", "strength"): date(2026, 10, 1)}) == {"strength": date(2026, 10, 1)}


def test_strength_history_alone_never_marks_swims_rides_and_runs_missed(settings):
    week = a_week(settings)
    first = plan_week(settings, week)
    after = week.start + timedelta(days=7)
    tracked = tracked_by_sport({("macrofactor", "strength"): week.start - timedelta(days=60)})
    actuals = match_week(first, [], UTC, after, tracked)
    for p in first.placements:
        status = actuals.session(p).status
        if p.session.sport is Sport.STRENGTH:
            assert status is Status.MISSED
        else:
            assert status is None, p.session.name


def test_the_store_reports_each_sources_first_day_per_sport(tmp_path):
    store = Store(tmp_path / "db")
    for i, (source, sport, day) in enumerate(
        [("garmin", "run", 20), ("garmin", "run", 12), ("garmin", "swim", 15), ("macrofactor", "strength", 3)]
    ):
        start = datetime(2027, 1, day, 7, tzinfo=UTC)
        store.save_activity(Activity(source, str(i), sport, sport, None, start, 3600))
    assert store.first_days() == {
        ("garmin", "run"): date(2027, 1, 12),
        ("garmin", "swim"): date(2027, 1, 15),
        ("macrofactor", "strength"): date(2027, 1, 3),
    }


# Low readiness


def hard_day(settings: Settings, week, first) -> int:
    return next(p.day for p in first.placements if p.session.endurance and p.session.hard and 0 < p.day < 6)


@pytest.mark.parametrize(
    ("levels", "fires", "reason"),
    [
        ({0: Level.RED}, True, "Readiness is red."),
        ({0: Level.YELLOW, 1: Level.YELLOW}, True, "Readiness was yellow two days running."),
        ({0: Level.YELLOW, 1: Level.RED}, True, "Readiness was yellow two days running."),
        ({0: Level.YELLOW}, False, None),
        ({0: Level.YELLOW, 1: Level.GREEN}, False, None),
        ({0: Level.GREEN, 1: Level.RED}, False, None),
    ],
)
def test_low_readiness_makes_todays_hard_session_easy(settings, levels, fires, reason):
    week = a_week(settings)
    first = plan_week(settings, week)
    day = hard_day(settings, week, first)
    today = week.start + timedelta(days=day)
    readiness = {today - timedelta(days=ago): level for ago, level in levels.items()}
    actuals = match_week(first, [], UTC, today, None)
    actions = evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(today, readiness=readiness))
    easier = [a.change for a in actions if a.change.kind is ChangeKind.EASIER]
    if not fires:
        assert not easier
        return
    hard = next(p for p in first.placements if p.day == day and p.session.hard)
    assert [c.session for c in easier] == [hard.session.id]
    assert easier[0].reason == reason

    edits = applied(WeekEdits(), actions, week.start)
    second = plan_week(settings, week, edits, last_solve=first, today=today, actuals=actuals)
    assert_hard_rules(settings, second)
    now = next(p for p in second.placements if p.session.id == hard.session.id)
    assert not now.session.hard and now.session.name.startswith("Easy") and now.minutes == hard.minutes
    # It stays where the hard session was, and no other hard session takes its day.
    assert (now.day, now.window, now.start) == (hard.day, hard.window, hard.start)
    assert not [p for p in second.placements if p.day == day and p.session.endurance and p.session.hard]
    same_past(first, second, day)
    row = next(r for r in adaptation.rows(week, second, edits, conditions.reason_icon) if r.icon == "heart")
    day_name = today.strftime("%A")
    assert row.what.startswith(f"{day_name}: ") and " became an easy " in row.what and row.why == reason
    assert row.undo == f"readiness-{hard.session.id}"


def test_a_done_session_is_never_made_easy(settings):
    week = a_week(settings)
    first = plan_week(settings, week)
    day = hard_day(settings, week, first)
    today = week.start + timedelta(days=day)
    hard = next(p for p in first.placements if p.day == day and p.session.hard)
    start = datetime.combine(today, datetime.min.time(), UTC) + timedelta(hours=7)
    sport = "bike" if hard.session.sport is Sport.BRICK else hard.session.sport.value
    done = Activity("test", "1", sport, sport, None, start, hard.minutes * 60)
    actuals = match_week(first, [done], UTC, today, None)
    if hard.session.sport is Sport.BRICK:
        pytest.skip("a brick needs two activities")
    actions = evaluate(
        settings, week, first, actuals, WeekEdits(), None, None, quiet(today, readiness={today: Level.RED})
    )
    assert not actions


# Fatigue, ramp and under-fuelling: next week's hours


def two_weeks(settings: Settings, index: int = 6):
    weeks = season(settings)
    return weeks[index], weeks[index + 1]


def test_deep_fatigue_cuts_next_weeks_hours(settings):
    week, following = two_weeks(settings)
    first = plan_week(settings, week)
    today = week.start + timedelta(days=2)
    actuals = match_week(first, [], UTC, today, None)
    assert not evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), quiet(today, form=-29.0))
    actions = evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), quiet(today, form=-34.4))
    (action,) = actions
    assert action.week_start == following.start
    c = action.change
    assert c.rule is Rule.FATIGUE and c.hours == round(following.hours * 0.9, 1)
    assert c.reason == "Form is −34, under −30: fatigue is deep."
    next_edits = applied(WeekEdits(), actions, following.start)
    planned = plan_week(settings, following, previous_week=first)
    cut = plan_week(settings, following, next_edits, previous_week=first)
    assert cut.planned_minutes < planned.planned_minutes
    assert_hard_rules(settings, cut, day_before(first))
    (row,) = adaptation.rows(following, cut, next_edits, conditions.reason_icon)
    assert row.what == f"Hours cut to {c.hours:g} from {following.hours:g}" and row.undo == "fatigue"


def test_a_fast_ramp_holds_next_week_at_this_weeks_hours():
    settings = Settings()
    weeks = season(settings)
    # A loading week followed by a bigger one.
    i = next(i for i, w in enumerate(weeks[:-1]) if weeks[i + 1].hours > w.hours)
    week, following = weeks[i], weeks[i + 1]
    first = plan_week(settings, week)
    today = week.start + timedelta(days=2)
    actuals = match_week(first, [], UTC, today, None)
    assert not evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), quiet(today, ramp=7.0))
    (action,) = evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), quiet(today, ramp=8.25))
    assert action.change.rule is Rule.RAMP and action.change.hours == week.hours
    assert action.change.reason == "Fitness rose 8.2 in 7 days, more than 7."
    # Before a lighter week there is nothing to hold.
    j = next(i for i, w in enumerate(weeks[:-1]) if weeks[i + 1].hours < w.hours and not weeks[i + 1].race_week)
    lighter = evaluate(
        settings, weeks[j], first, actuals, WeekEdits(), weeks[j + 1], WeekEdits(), quiet(today, ramp=12.0)
    )
    assert not lighter


def test_under_fuelling_holds_next_weeks_hours_and_raises_its_carbohydrate(settings):
    weeks = season(settings)
    i = next(i for i, w in enumerate(weeks[:-1]) if weeks[i + 1].hours > w.hours)
    week, following = weeks[i], weeks[i + 1]
    first = plan_week(settings, week)
    today = week.start + timedelta(days=3)
    last = today - timedelta(days=1)
    week_days = tuple(last - timedelta(days=i) for i in range(6, -1, -1))
    low = (today - timedelta(days=5), today - timedelta(days=3), today - timedelta(days=1))
    actuals = match_week(first, [], UTC, today, None)
    signals = quiet(today, fuelling=n.LowIntake(last, week_days, low))
    (action,) = evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), signals)
    c = action.change
    assert c.rule is Rule.FUELLING and c.carbs and c.hours == week.hours
    days = n._join_days(list(low))
    assert c.reason == f"You ate well under what you burned on 3 of the 7 days to {n._day(last)} ({days})."
    next_edits = applied(WeekEdits(), [action], following.start)
    rows = adaptation.rows(following, plan_week(settings, following, next_edits), next_edits, conditions.reason_icon)
    # A test week's strength switched for a test (`adaptation.muscle_rows`) is its own row.
    (row,) = [r for r in rows if not (r.undo or "").startswith("muscles-")]
    assert row.icon == "nutrition" and row.undo == "fuelling"


def test_raised_targets_go_up_a_little_within_the_days_range():
    day = date(2027, 2, 16)
    training = {day: [n.Training("Tempo", "run", 60, n.Intensity.HARD)]}
    usual = n.day_targets(training, day, 74)
    raised = n.day_targets(training, day, 74, raised=True)
    assert usual.carbs_per_kg == "5–7 g per kg" and raised.carbs_per_kg == "6–7 g per kg"
    assert raised.carbs_g == (440, 520) and usual.carbs_g == (370, 520)
    assert "Raised a little this week" in raised.reason


@pytest.mark.parametrize(
    ("band", "raised"),
    [(n.REST, (4, 5)), (n.MODERATE, (6, 7)), (n.HIGH, (7, 10)), (n.VERY_HIGH, (9, 12))],
)
def test_the_raise_is_one_g_per_kg_on_the_bottom_of_each_band(band, raised):
    assert n.raised_carbs(band) == raised


def test_the_raise_never_passes_the_bands_top():
    narrow = n.CarbBand("narrow", 5, 5.5, "A narrow band")
    assert n.raised_carbs(narrow) == (5.5, 5.5)


def test_the_hours_rules_never_touch_race_week(settings):
    weeks = season(settings)
    week, race = weeks[-2], weeks[-1]
    first = plan_week(settings, week)
    today = week.start + timedelta(days=2)
    signals = quiet(today, form=-50.0, ramp=20.0, fuelling=n.LowIntake(today, (today,) * 3, (today,) * 3))
    actions = evaluate(
        settings, week, first, match_week(first, [], UTC, today, None), WeekEdits(), race, WeekEdits(), signals
    )
    assert not actions


def test_each_rule_acts_once_per_week_even_after_undo(settings):
    week, following = two_weeks(settings)
    first = plan_week(settings, week)
    today = week.start + timedelta(days=2)
    actuals = match_week(first, [], UTC, today, None)
    signals = quiet(today, form=-40.0)
    next_edits = applied(
        WeekEdits(),
        evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), signals),
        following.start,
    )
    next_edits.changes[0].undone = True
    assert not evaluate(settings, week, first, actuals, WeekEdits(), following, next_edits, signals)


def test_thresholds_are_settings():
    settings = Settings(adaptation=AdaptationThresholds(form_floor=-20, fatigue_cut_percent=20, yellow_days=3))
    week, following = two_weeks(settings)
    first = plan_week(settings, week)
    today = week.start + timedelta(days=2)
    actuals = match_week(first, [], UTC, today, None)
    (action,) = evaluate(settings, week, first, actuals, WeekEdits(), following, WeekEdits(), quiet(today, form=-25.0))
    assert action.change.hours == round(following.hours * 0.8, 1)
    yellow = {today: Level.YELLOW, today - timedelta(days=1): Level.YELLOW}
    assert not evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(today, readiness=yellow))


# The whole season with the rules' changes keeps every hard rule


def test_every_week_keeps_the_hard_rules_with_the_rules_changes(settings):
    previous = None
    for week in season(settings):
        first = plan_week(settings, week, previous_week=previous)
        edits = WeekEdits()
        for p in first.placements:
            if p.session.endurance and p.session.hard:
                edits.changes.append(
                    adaptation._session_change(Rule.READINESS, ChangeKind.EASIER, p, "Readiness is red.")
                )
        edits.changes.append(
            adaptation.Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="x", hours=round(week.hours * 0.9, 1))
        )
        schedule = plan_week(settings, week, edits, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not any(p.session.hard for p in schedule.placements if p.session.endurance)
        previous = schedule


# Weather moves: Undo keeps the session where it was


def test_undoing_a_weather_move_keeps_the_session_outdoors_where_it_was():
    from forecasts import FREEZING_RAIN, forecast_json

    may = date(2027, 5, 10)
    settings = Settings(location=Location(name="Testville", latitude=10.0, longitude=20.0))
    week = week_for(settings, may)
    first = plan_week(settings, week)
    target = next(p for p in first.placements if not p.indoor and p.session.sport is Sport.RUN)
    fc = weather.parse_open_meteo(
        forecast_json(may, bad={may + timedelta(days=target.day): FREEZING_RAIN}), datetime.now(UTC), 10.0, 20.0
    )
    w = conditions.hour_weather(settings, fc, may, may)
    second = plan_week(
        settings, week, last_solve=first, weather=conditions.penalties(w), weather_reasons=conditions.reasons(w)
    )
    moved = next(p for p in second.placements if p.session.id == target.session.id)
    assert moved.weather_change and (moved.was_day, moved.was_window, moved.was_start, moved.was_indoor) == (
        target.day,
        target.window,
        target.start,
        False,
    )
    edits = WeekEdits()
    edits.keep_session(
        Keep(
            session=target.session.id,
            weekday=moved.was_day,
            window=moved.was_window,
            start=moved.was_start,
            indoor=False,
            weather_ok=True,
        )
    )
    third = plan_week(
        settings, week, edits, last_solve=second, weather=conditions.penalties(w), weather_reasons=conditions.reasons(w)
    )
    back = next(p for p in third.placements if p.session.id == target.session.id)
    assert (back.day, back.window, back.start, back.indoor) == (target.day, target.window, target.start, False)
    # Where the athlete put it back, in the freezing rain: Trade-offs says so.
    assert back.weather_change is None and back.weather_penalty > 0
    day = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[back.day]
    assert f"{back.session.name} on {day} is outdoors despite a poor forecast, where you put it." in third.tradeoffs
    assert_hard_rules(settings, third)
    # And it stays there through later re-solves.
    fourth = plan_week(settings, week, edits, last_solve=third, weather=conditions.penalties(w))
    again = next(p for p in fourth.placements if p.session.id == target.session.id)
    assert (again.day, again.window, again.start, again.indoor) == (target.day, target.window, target.start, False)


# In the app: after a sync, on the week page, and Undo


def red(store: Store, day: date) -> None:
    off = (
        Signal(SignalName.HRV, 40.0, 60.0, 52.0, 68.0, judged=True, off=True),
        Signal(SignalName.BODY_BATTERY, 15.0, judged=True, off=True),
    )
    store.save_readiness(day, "red", json.dumps(Readiness(day, Level.RED, off).as_dict()))


@pytest.fixture
def client(tmp_path):
    state = {"today": date(2027, 1, 19)}
    app = create_app(tmp_path / "t.db", today=lambda: state["today"])
    with TestClient(app) as c:
        sign_in(c)
        c.state = state
        yield c


def test_after_a_sync_red_readiness_changes_today_and_undo_puts_it_back(client):
    store = client.app.state.store
    settings = store.settings()
    week = next(w for w in season(settings) if not w.recovery and w.start > settings.plan_start + timedelta(days=21))
    ensure_solved(store, week.start, through=week.start)
    schedule = store.schedule(week.start)
    day = hard_day(settings, week, schedule)
    today = week.start + timedelta(days=day)
    client.state["today"] = today
    hard = next(p for p in schedule.placements if p.day == day and p.session.hard)

    assert adapt(store, today) == []  # nothing to act on
    red(store, today)
    assert adapt(store, today) == [week.start]
    after = store.schedule(week.start)
    now = next(p for p in after.placements if p.session.id == hard.session.id)
    assert not now.session.hard
    assert adapt(store, today) == []  # once

    page = client.get(f"/week/{week.start.isoformat()}").text
    assert "Changes the app made" in page and "Readiness is red." in page
    assert f"/week/{week.start.isoformat()}/changes/readiness-{hard.session.id}/undo" in page
    assert "i-undo" in page

    # Today says what the session was, why it changed, and offers Undo (the design's low-readiness state).
    today_page = client.get("/today").text
    assert "Two signals are clearly off, so today's hard session is now easy." in today_page
    assert f"Was {adaptation._lower(hard.session.name)} ({hard.minutes} min, hard). Readiness is red." in today_page
    assert 'class="link-button">Undo</button>' in today_page and 'class="session-title" href=' in today_page

    r = client.post(
        f"/week/{week.start.isoformat()}/changes/readiness-{hard.session.id}/undo",
        data={"back": "today"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/today"
    back = next(p for p in store.schedule(week.start).placements if p.session.id == hard.session.id)
    assert back.session.hard and back.session.name == hard.session.name
    assert store.edits(week.start).change(f"readiness-{hard.session.id}").undone
    assert adapt(store, today) == []  # undone stays undone
    assert "Readiness is red." not in client.get(f"/week/{week.start.isoformat()}").text
    # A change already undone (in another tab): the week's own address says so.
    r = client.post(f"/week/{week.start.isoformat()}/changes/nothing/undo", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/week/{week.start.isoformat()}?notice=undone"


def test_under_fuelling_after_an_import_restores_the_banners_sentence(client):
    store = client.app.state.store
    today = n_today = date(2027, 2, 16)
    client.state["today"] = today
    ensure_solved(store, today, through=today + timedelta(days=7))
    add_days(store, "macrofactor", four_weeks(low_days={2, 4, 6}))
    text = client.get("/nutrition").text
    assert "You ate well under what you burned on 3 of the last 7 days" in text
    assert "Carbohydrate targets are raised a little" not in text

    store.save_settings(store.settings().model_copy(update={"timezone": "UTC"}))
    changed = adapt(store, n_today)
    following = n_today - timedelta(days=n_today.weekday()) + timedelta(days=7)
    assert following in changed
    change = store.edits(following).change("fuelling")
    assert change is not None and change.carbs
    text = client.get("/nutrition").text
    assert (
        ". Carbohydrate targets are raised a little, and next "
        "week&#39;s hours won&#39;t go up. If intake stays low for weeks, a sports dietitian can help." in text
    )
    page = client.get(f"/week/{following.isoformat()}").text
    # Next week is no bigger than this one, so the hold doesn't lower it: only the carbohydrate shows.
    assert "Carbohydrate targets raised a little" in page and "hours held at" not in page

    # The QA case: Today on a day of the raised week shows a range a step above the usual one, never "740–740".
    store.save_settings(store.settings().model_copy(update={"body_weight_kg": 74.0}))
    for offset in range(7):
        day = following + timedelta(days=offset)
        client.state["today"] = day
        raised = n.fuelling_today(store, day)
        assert raised is not None and raised.raised
        lo, hi = raised.carbs_g
        assert lo < hi
        assert raised.carbs_g_per_kg == n.raised_carbs(raised.band)
        html = client.get("/today").text
        assert f"{lo}–{hi} <small>g</small>" in html and raised.carbs_per_kg in html
        assert f"{hi}–{hi}" not in html
    client.state["today"] = n_today

    undo(store, week_for(store.settings(), following), "fuelling", n_today)
    assert "Carbohydrate targets are raised a little" not in client.get("/nutrition").text


def test_the_settings_page_has_the_adaptation_thresholds(client):
    text = client.get("/settings/app").text
    assert "When the plan adapts" in text and 'name="ad_form_floor" value="-30"' in text


def test_rules_never_touch_past_days_end_to_end(tmp_path):
    store = Store(tmp_path / "db")
    store.save_settings(Settings())
    settings = store.settings()
    week = a_week(settings)
    solve_week(store, week, week.start)
    first = store.schedule(week.start)
    # Synced from the start of the week, nothing done since: Monday to Wednesday missed; red readiness today.
    thursday = week.start + timedelta(days=3)
    store.save_activity(
        Activity("garmin", "1", "other", "walking", None, datetime.combine(week.start, datetime.min.time(), UTC), 600)
    )
    red(store, thursday)
    adapt(store, thursday)
    after = store.schedule(week.start)
    assert_hard_rules(settings, after)
    first_open = 3
    kept = {p.session.id for p in after.placements if p.day < first_open}
    for p in first.placements:
        if p.day < first_open and p.session.id in kept:
            q = next(q for q in after.placements if q.session.id == p.session.id)
            assert (q.day, q.window, q.start, q.session.name, q.minutes) == (
                p.day,
                p.window,
                p.start,
                p.session.name,
                p.minutes,
            )
    # Nothing new lands on a day that is over.
    assert {p.session.id for p in after.placements if p.day < first_open} <= {
        p.session.id for p in first.placements if p.day < first_open
    }


# A missed hard session after red readiness (the persona QA run)


def synced_from(store: Store, day: date) -> None:
    """Something synced at the start of ``day``, so every sport is tracked from then: nothing since is a miss."""
    start = datetime.combine(day, datetime.min.time(), UTC)
    store.save_activity(Activity("garmin", "1", "other", "walking", None, start, 600))


def retried(store: Store, week) -> set[str]:
    return {c.session for c in store.edits(week.start).active(ChangeKind.RETRY)}


def test_a_missed_hard_session_isnt_made_up_after_red_readiness_or_on_the_long_session_day(tmp_path, one_worker):
    # One of the equally good weeks, the same each run: today's hard session made easy needs one on Saturday.
    one_worker(5)
    # Week 3: nothing done since Monday, two poor nights, a sync on Saturday morning.
    store = Store(tmp_path / "db")
    store.save_settings(Settings())
    settings = store.settings()
    week = season(settings)[2]
    solve_week(store, week, week.start)
    first = store.schedule(week.start)
    saturday = week.start + timedelta(days=5)
    synced_from(store, week.start)
    red(store, saturday - timedelta(days=1))
    red(store, saturday)
    assert adapt(store, saturday) == [week.start]
    after = store.schedule(week.start)
    assert_hard_rules(settings, after, locked={p.session.id for p in after.placements if p.day < 5})
    missed = retried(store, week)
    assert missed and all(p.session.hard for p in first.placements if p.session.id in missed)
    assert_retry_rules(after, missed, {4, 5, 6}, first_open=5)
    # Saturday and Sunday hold the long sessions and follow red readiness: no open day is left, so each missed
    # hard session stays where it was missed, dropped, and says why.
    was = {p.session.id: (p.day, p.window, p.start) for p in first.placements}
    for p in after.placements:
        if p.session.id in missed:
            assert (p.day, p.window, p.start) == was[p.session.id]
    rows = adaptation.rows(week, after, store.edits(week.start), conditions.reason_icon)
    dropped = [r for r in rows if r.what.endswith(" dropped")]
    assert len(dropped) == len(missed)
    assert all(r.why == adaptation.DROPPED_HARD and r.icon == "x" for r in dropped)
    assert not [r for r in rows if " moved to " in r.what]
    # Today's hard session is still made easy.
    assert any(r.why == "Readiness is red." for r in rows)


def test_red_readiness_after_a_missed_session_was_moved_takes_it_off_that_day(settings):
    week, first, friday, actuals = missed_week(settings)
    edits = applied(
        WeekEdits(), evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(friday)), week.start
    )
    second = plan_week(settings, week, edits, last_solve=first, today=friday, actuals=actuals)
    missed = {c.session for c in edits.active(ChangeKind.RETRY)}
    moved = [p for p in second.placements if p.session.id in missed and p.session.hard and p.day >= 4]
    assert moved, "a missed hard session needs an open day to move to"
    # Then readiness is red the day before it, or that day: it doesn't stay there.
    for p in moved:
        recover = {p.day}
        third = plan_week(settings, week, edits, last_solve=second, today=friday, actuals=actuals, recover_days=recover)
        assert_hard_rules(settings, third, locked={q.session.id for q in third.placements if q.day < 4})
        assert_retry_rules(third, missed, recover, first_open=4)
        now = next(q for q in third.placements if q.session.id == p.session.id)
        change = edits.change(f"missed-{p.session.id}")
        # Elsewhere in the open days, or back where it was missed (dropped): never lost.
        assert now.day != p.day and (
            now.day >= 4 or (now.day, now.window, now.start) == (change.weekday, change.window, change.start)
        )
        assert p.session not in third.dropped


def test_a_missed_hard_session_never_goes_onto_the_long_session_day(settings):
    week, first, friday, actuals = missed_week(settings)
    edits = applied(
        WeekEdits(), evaluate(settings, week, first, actuals, WeekEdits(), None, None, quiet(friday)), week.start
    )
    second = plan_week(settings, week, edits, last_solve=first, today=friday, actuals=actuals)
    missed = {c.session for c in edits.active(ChangeKind.RETRY)}
    assert_retry_rules(second, missed, first_open=4)
    # Where the athlete puts it themselves, it goes, even on the long-session day.
    long = next(p for p in second.placements if p.session.long and p.day >= 4)
    hard = next(p for p in first.placements if p.session.id in missed and p.session.hard)
    window = next(w for w in settings.windows(long.day) if w.name != long.window)
    pin = Pin(long.day, window.name, window.start, None, hard.indoor)
    third = plan_week(
        settings, week, edits, last_solve=second, today=friday, actuals=actuals, pinned={hard.session.id: pin}
    )
    assert next(p for p in third.placements if p.session.id == hard.session.id).day == long.day


def test_the_week_header_and_rows_give_the_target_after_the_hours_rules(client):
    """The QA case: "6.9 h planned of 7 h" under "Hours cut to 6.3", and a cut and a hold as two rows."""
    store = client.app.state.store
    today = client.state["today"]
    following = today - timedelta(days=today.weekday())
    week = week_for(store.settings(), following)
    assert week is not None and not week.recovery
    cut, held = round(week.hours * 0.8, 1), round(week.hours * 0.9, 1)
    edits = store.edits(following)
    edits.changes += [
        adaptation.Change(rule=Rule.RAMP, kind=ChangeKind.HOURS, reason="Fitness rose 8.0.", hours=held),
        adaptation.Change(rule=Rule.FATIGUE, kind=ChangeKind.HOURS, reason="Fatigue is deep.", hours=cut),
    ]
    store.save_edits(following, edits)
    page = client.get(f"/week/{following.isoformat()}").text
    assert f"h planned of {cut:g} h" in page and f"of {week.hours:g} h<" not in page
    assert f"Hours cut to {cut:g} from {week.hours:g}" in page
    assert "Fatigue is deep. The fast-ramp hold no longer matters." in page
    assert "Hours held at" not in page
