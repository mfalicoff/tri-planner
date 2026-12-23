"""Other activities: their rules in the scheduler, and reading settings and weeks saved with hockey."""

import json
from datetime import time

from rules import assert_hard_rules

from tri_planner.core.settings import ActivityIntensity, ActivityTime, OtherActivity, Settings
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import Occurrence, WeekEdits, day_before, fixed_events, occurrences_for, plan_week
from tri_planner.planning.solver import solve
from tri_planner.planning.week_types import DayBefore, FixedEvent, FixedKind, ScheduleRequest
from tri_planner.storage.store import Store


def _with(settings: Settings, *activities: OtherActivity) -> Settings:
    return settings.model_copy(update={"activities": [*settings.activities, *activities]})


def test_a_long_session_the_day_after_a_leg_loading_activity_is_the_athletes_call(settings):
    # A Friday-evening activity that loads the legs: a long session on Saturday has tired legs (MAZ-474), which the
    # planner avoids and, when it can't, asks about (Your call).
    football = OtherActivity(
        id="football",
        name="Football",
        intensity=ActivityIntensity.MODERATE,
        legs=True,
        minutes=90,
        times=[ActivityTime(weekday=4, start=time(17))],
    )
    s = _with(settings, football)
    previous = None
    for week in season(s):
        schedule = plan_week(s, week, previous_week=previous)
        assert_hard_rules(s, schedule, day_before(previous))
        asked = {d["session"]: d["rules"] for d in schedule.decisions}
        for p in schedule.placements:
            if p.day == 5 and p.session.long:
                assert "tired_legs" in asked.get(p.session.id, []), week.number
        previous = schedule


def test_an_activity_that_spares_the_legs_does_not_move_the_long_session(settings):
    coaching = OtherActivity(
        name="Coaching", intensity=ActivityIntensity.EASY, times=[ActivityTime(weekday=4, start=time(17))]
    )
    s = _with(settings, coaching)
    week = season(s)[6]
    schedule = plan_week(s, week)
    assert_hard_rules(s, schedule)
    assert any(p.session.long and p.day == 5 for p in schedule.placements)


def test_hard_activities_are_hard_days_and_easy_ones_are_not(settings):
    week = season(settings)[6]
    fixed = [
        FixedEvent(0, time(17), 60, FixedKind.ACTIVITY, "Climbing", ActivityIntensity.HARD),
        FixedEvent(2, time(17), 120, FixedKind.ACTIVITY, "Family evening", ActivityIntensity.EASY),
    ]
    assert fixed[0].hard and fixed[0].hard_activity and not fixed[1].hard
    schedule = solve(settings, ScheduleRequest(week.start, sessions_for(settings, week), fixed=fixed))
    assert_hard_rules(settings, schedule)
    hard_on = {p.day for p in schedule.placements if p.session.endurance and p.session.hard}
    # Hard sessions avoid the days either side of the hard activity when they can.
    assert 1 not in hard_on


def test_a_key_session_after_a_hard_activity_is_explained_by_name(settings):
    week = season(settings)[6]
    s = settings.model_copy(deep=True)
    s.penalties.key_after_game = 0  # let the solver put a key session there
    edits = WeekEdits(activities=[Occurrence(activity="hockey-game", weekday=d, start=time(17)) for d in range(6)])
    schedule = plan_week(s, week, edits)
    notes = [t for t in schedule.tradeoffs if "the day after" in t]
    assert notes and all("Hockey game, a hard activity" in t for t in notes)


def test_sunday_legs_carry_into_monday(settings):
    week = season(settings)[6]
    req = ScheduleRequest(week.start, sessions_for(settings, week), fixed=fixed_events(settings, week, None))
    req.before = DayBefore(legs=True, hard_activity=True)
    schedule = solve(settings, req)
    assert not [p for p in schedule.placements if p.day == 0 and p.session.long]


def test_a_week_edit_for_a_deleted_activity_is_ignored(settings):
    edits = WeekEdits(activities=[Occurrence(activity="gone", weekday=1, start=time(17))])
    assert occurrences_for(settings, edits) == []


def test_settings_saved_with_hockey_become_two_activities():
    old = {
        "race_name": "Test race",
        "hockey": [
            {"weekday": 0, "slot": "pm", "kind": "practice", "minutes": 60},
            {"weekday": 2, "slot": "pm", "kind": "game", "minutes": 90},
            {"weekday": 4, "slot": "mid", "kind": "game", "minutes": 75},
        ],
    }
    s = Settings.model_validate_json(json.dumps(old))
    game, practice = s.activities
    assert (game.id, game.name, game.intensity, game.legs, game.minutes) == (
        "hockey-game",
        "Hockey game",
        ActivityIntensity.HARD,
        True,
        90,
    )
    # Saved in a slot: the slot's start time.
    assert [(t.weekday, t.start) for t in game.times] == [(2, time(17)), (4, time(11))]
    assert (practice.name, practice.intensity, practice.minutes) == ("Hockey practice", ActivityIntensity.MODERATE, 60)
    assert "hockey" not in s.model_dump()
    assert Settings.model_validate_json(json.dumps({"hockey": []})).activities[0].times == []


def test_week_edits_saved_with_hockey_keep_their_games(settings):
    old = {"hockey": [{"weekday": 5, "slot": "pm", "kind": "game", "minutes": 60}], "blocked": []}
    edits = WeekEdits.model_validate_json(json.dumps(old))
    assert edits.activities == [Occurrence(activity="hockey-game", weekday=5, start=time(17), minutes=60)]
    assert WeekEdits.model_validate_json(json.dumps({"hockey": None, "blocked": []})).activities is None
    event = fixed_events(settings, season(settings)[6], edits)[0]
    assert (event.label, event.minutes, event.hard, event.legs) == ("Hockey game", 60, True, True)


def test_stored_rows_from_before_other_activities_load(tmp_path):
    store = Store(tmp_path / "old.db")
    settings = Settings()
    week = season(settings)[6]
    schedule = plan_week(settings, week)
    store.save_schedule(schedule)
    # Rewrite the stored rows the way the hockey version saved them.
    row = json.loads(store.db.execute("select json from schedules").fetchone()[0])
    row["fixed"] = [
        {"day": 3, "slot": "pm", "kind": "game", "label": "Hockey game", "minutes": 75},
        {"day": 1, "slot": "pm", "kind": "practice", "label": "Hockey practice", "minutes": 75},
    ]
    row["before"] = {"hard": False, "strength": False, "game": True}
    old_settings = {"hockey": [{"weekday": 3, "slot": "pm", "kind": "game", "minutes": 75}]}
    old_edits = {"hockey": [], "blocked": [{"weekday": 6, "slot": "am"}]}
    with store.db:
        store.db.execute("update schedules set json = ?", (json.dumps(row),))
        store.db.execute("insert into settings (id, json) values (1, ?)", (json.dumps(old_settings),))
        store.db.execute(
            "insert into week_edits (week_start, json) values (?, ?)", (week.start.isoformat(), json.dumps(old_edits))
        )
    loaded = store.schedule(week.start)
    assert loaded is not None
    game, practice = loaded.fixed
    assert game.kind is FixedKind.ACTIVITY and game.hard and game.legs
    assert practice.intensity is ActivityIntensity.MODERATE and not practice.hard
    assert loaded.before == DayBefore(hard_activity=True)
    assert [a.name for a in store.settings().activities] == ["Hockey game", "Hockey practice"]
    edits = store.edits(week.start)
    blocked = edits.blocked[0]
    assert edits.activities == [] and (blocked.weekday, blocked.start, blocked.end) == (6, time(6), time(9))
    store.save_schedule(loaded)
    assert store.schedule(week.start) == loaded
