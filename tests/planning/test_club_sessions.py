"""Other activities that count as a sport (a club ride, a swim squad), and an activity that blocks a long session or
sits the day before the race."""

from datetime import UTC, date, datetime, time, timedelta

from rules import assert_hard_rules

from tri_planner.core.settings import (
    ActivityIntensity,
    ActivitySport,
    ActivityTime,
    OtherActivity,
    Routine,
    Settings,
    Window,
)
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.planner import (
    WeekEdits,
    _base_sessions,
    count_activities,
    day_before,
    fixed_events,
    occurrences_for,
    plan_week,
)
from tri_planner.planning.sessions import Intensity, Phase, Sport
from tri_planner.planning.week_types import FixedKind
from tri_planner.training.matching import match_week
from tri_planner.web.week_view import activity_skips

CLUB_RIDE = OtherActivity(
    id="club-ride",
    name="Club ride",
    intensity=ActivityIntensity.HARD,
    legs=True,
    minutes=180,
    times=[ActivityTime(weekday=5, start=time(6))],
)
SQUAD = OtherActivity(
    id="squad",
    name="Masters swim squad",
    intensity=ActivityIntensity.MODERATE,
    minutes=75,
    sport=ActivitySport.SWIM,
    times=[ActivityTime(weekday=1, start=time(5, 30)), ActivityTime(weekday=3, start=time(5, 30))],
)


def _w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=time.fromisoformat(start), end=time.fromisoformat(end))


def _club_athlete(*activities: OtherActivity) -> Settings:
    """A 70.3 athlete training before work, at lunch and in the evening, with the club's sessions."""
    return Settings(
        race_date=date(2027, 6, 13),
        plan_start=date(2026, 12, 14),
        min_hours=13,
        max_hours=16,
        routine=Routine(
            weekdays=[_w("Morning", "05:00", "08:00"), _w("Lunch", "11:30", "13:00"), _w("Evening", "18:30", "21:00")],
            weekends=[_w("Morning", "05:00", "11:00"), _w("Evening", "17:30", "20:00")],
        ),
        activities=list(activities),
    )


def _season(s: Settings, edits=None):
    previous = None
    for week in season(s):
        schedule = plan_week(s, week, (edits or {}).get(week.start), previous_week=previous)
        yield week, schedule, day_before(previous)
        previous = schedule


def test_without_a_sport_an_activity_counts_as_nothing():
    s = _club_athlete(CLUB_RIDE)
    week = season(s)[3]
    plain = plan_week(_club_athlete(), week)
    with_ride = plan_week(s, week)
    # The same sessions are planned (where they go may differ), and the ride isn't in the planned hours.
    assert sorted(p.session.id for p in plain.placements) + sorted(x.id for x in plain.dropped) == sorted(
        p.session.id for p in with_ride.placements
    ) + sorted(x.id for x in with_ride.dropped)
    ride = next(f for f in with_ride.fixed if f.kind is FixedKind.ACTIVITY)
    assert ride.sport is None and not ride.counts_as and not ride.long
    assert with_ride.planned_minutes == sum(p.total_minutes for p in with_ride.placements if p.session.endurance)


def test_a_club_ride_as_long_as_the_long_ride_is_the_long_ride():
    ride = CLUB_RIDE.model_copy(update={"sport": ActivitySport.BIKE, "intensity": ActivityIntensity.MODERATE})
    s = _club_athlete(ride)
    base = next(w for w in season(s) if w.phase is Phase.BASE and not w.recovery and not w.test)
    events = fixed_events(s, base, None)
    club = next(f for f in events if f.label == "Club ride")
    assert club.sport == "bike" and club.counts_as == "Long ride" and club.long
    schedule = plan_week(s, base)
    assert_hard_rules(s, schedule)
    ids = [p.session.id for p in schedule.placements] + [x.id for x in schedule.dropped]
    assert not any(p.session.name == "Long ride" for p in schedule.placements)
    assert len(ids) == len(set(ids))
    # Nothing else rides on Saturday, and the week's riding counts the club ride.
    assert not [p for p in schedule.placements if p.day == 5 and p.session.sport in (Sport.BIKE, Sport.BRICK)]
    assert any("Club ride on Sat counts as the week's long session" in t for t in schedule.tradeoffs)
    assert schedule.planned_minutes >= sum(p.total_minutes for p in schedule.placements if p.session.endurance) + 180


def test_counting_keeps_the_sports_hours_and_never_replaces_tests_or_the_rehearsal():
    s = _club_athlete()
    counted = [("ride", Sport.BIKE, 180, True), ("squad-1", Sport.SWIM, 75, False), ("squad-2", Sport.SWIM, 75, False)]
    for week in season(s):
        base = _base_sessions(s, week, None)
        left, took = count_activities(base, counted)
        for key, replaced in took.items():
            assert not (replaced.test or replaced.rehearsal or replaced.eve), (week.number, replaced.name)
            # A moderate squad never takes a key hard session's place.
            assert not (key.startswith("squad") and replaced.key and replaced.hard), (week.number, replaced.name)
            assert not (replaced.key and replaced.intensity is Intensity.MODERATE), (week.number, replaced.name)
        for sport in (Sport.BIKE, Sport.SWIM):
            mine = [c for c in counted if c[1] is sport and c[0] in took]
            before = sum(x.minutes for x in base if x.sport is sport)
            after = sum(x.minutes for x in left if x.sport is sport)
            gone = sum(took[c[0]].minutes for c in mine)
            added = sum(c[2] for c in mine)
            # What it replaced goes, and what it runs over comes off the sport's easy sessions (one cut below its
            # shortest useful length goes whole): the sport's week stays about what the plan made it.
            assert after <= before - gone, week.number
            assert after + added >= before - 45 or not [x for x in left if x.sport is sport and not x.key], week.number


def test_a_season_with_a_club_ride_and_a_squad_keeps_every_hard_rule_and_counts_them():
    s = _club_athlete(CLUB_RIDE.model_copy(update={"sport": ActivitySport.BIKE}), SQUAD)
    for week, schedule, before in _season(s):
        assert_hard_rules(s, schedule, before)
        # No planned swim on a squad day, no planned ride on the club ride's day.
        for p in schedule.placements:
            if p.day in (1, 3):
                assert p.session.sport is not Sport.SWIM, (week.number, p.session.name)
            if p.day == 5:
                assert p.session.sport not in (Sport.BIKE, Sport.BRICK), (week.number, p.session.name)
        counted = sum(f.minutes for f in schedule.fixed if f.kind is FixedKind.ACTIVITY and f.sport)
        if not week.race_week:
            assert counted >= 150, week.number
        sessions = sum(p.total_minutes for p in schedule.placements if p.session.endurance)
        assert schedule.planned_minutes == sessions + counted


def test_a_synced_club_ride_is_the_club_ride_not_a_planned_ride():
    ride = CLUB_RIDE.model_copy(update={"sport": ActivitySport.BIKE, "times": [ActivityTime(weekday=2, start=time(6))]})
    s = _club_athlete(ride)
    week = season(s)[3]
    schedule = plan_week(s, week)
    club = next(f for f in schedule.fixed if f.label == "Club ride")
    wednesday = week.start + timedelta(days=2)
    synced = Activity("garmin", "1", "bike", "road_biking", "Saturday spin", _at(wednesday, 6, 5), 185 * 60.0)
    actuals = match_week(schedule, [synced], UTC, week.start + timedelta(days=7), week.start)
    assert actuals.event(club).done and actuals.event(club).minutes == 185
    assert not any(r.activities for r in actuals.sessions.values())
    assert actuals.done_minutes == 185


def _at(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def test_a_long_brick_the_day_after_a_leg_loading_club_ride_is_placed_and_asked_about():
    """Tired legs is the athlete's call (MAZ-474): the long brick the day after the leg-loading club ride isn't dropped,
    it is placed and asked about, the question naming the club ride. Skipping the ride this week takes its costs
    away."""
    s = _club_athlete(CLUB_RIDE)
    build = [w for w in season(s) if w.phase in (Phase.BUILD, Phase.PEAK) and not w.recovery]
    asked = 0
    for week in build:
        schedule = plan_week(s, week)
        assert not [x for x in schedule.dropped if x.long], week.number
        club = next(f for f in schedule.fixed if f.label == "Club ride")
        after = [p for p in schedule.placements if p.session.long and p.day == club.day + 1]
        if not after:
            continue
        asked += 1
        d = next(d for d in schedule.decisions if d["session"] == after[0].session.id)
        assert "tired_legs" in d["rules"] and "Club ride on Saturday" in d["cost"]
        # Without the club ride this week, the long session's legs are fresh.
        current = occurrences_for(s, None)
        current = [o for o in current if o.activity != CLUB_RIDE.id]
        again = plan_week(s, week, WeekEdits(activities=current))
        assert_hard_rules(s, again)
        assert not [d for d in again.decisions if "Club ride" in d["cost"]], week.number
    assert asked, "no long session followed the club ride: the test no longer covers it"


def test_race_week_names_a_hard_activity_the_day_before_the_race_and_offers_to_skip_it():
    s = _club_athlete(CLUB_RIDE)
    race_week = season(s)[-1]
    schedule = plan_week(s, race_week)
    assert any(
        "Club ride on Sat is the day before the race, and hard and tires the legs" in t for t in schedule.tradeoffs
    )
    skips = activity_skips(s, None, schedule)
    assert [(k["kind"], k["label"]) for k in skips] == [("eve", "Skip the club ride on Saturday")]
    # Another week has no race the next day.
    assert not activity_skips(s, None, plan_week(s, season(s)[3]))


def test_an_easy_activity_the_day_before_the_race_is_not_named():
    easy = CLUB_RIDE.model_copy(update={"intensity": ActivityIntensity.EASY, "legs": False})
    s = _club_athlete(easy)
    schedule = plan_week(s, season(s)[-1])
    assert not any("day before the race" in t for t in schedule.tradeoffs)


def test_a_club_ride_is_not_counted_again_as_other_cardio():
    from tri_planner.replanning.service import routine_cardio_hours

    hockey = OtherActivity(name="Hockey", intensity=ActivityIntensity.HARD, minutes=60, times=CLUB_RIDE.times)
    assert routine_cardio_hours(_club_athlete(CLUB_RIDE, hockey)) == 2.0
    ride = CLUB_RIDE.model_copy(update={"sport": ActivitySport.BIKE})
    assert routine_cardio_hours(_club_athlete(ride, hockey)) == 0.5


def test_moving_a_swim_onto_a_squad_day_says_the_squad_counts_as_a_swim():
    from tri_planner.planning.week_rules import day_conflict

    s = _club_athlete(SQUAD)
    week = season(s)[3]
    schedule = plan_week(s, week)
    swim = next(p.session for p in schedule.placements if p.session.sport is Sport.SWIM)  # the threshold swim
    tuesday = [f for f in schedule.fixed if f.day == 1]
    assert day_conflict(s, swim, 1, [], tuesday) == "Masters swim squad on Tuesday counts as a swim"
    run = next(p.session for p in schedule.placements if p.session.sport is Sport.RUN and not p.session.long)
    assert day_conflict(s, run, 1, [], tuesday) is None


def test_the_blocking_activity_is_kept_when_the_week_is_stored(tmp_path):
    from tri_planner.storage.store import _schedule_from_json, _schedule_to_json

    s = _club_athlete(CLUB_RIDE)
    week = next(w for w in season(s) if w.phase is Phase.BUILD and not w.recovery)
    schedule = plan_week(s, week)
    # The club ride no longer blocks a long session (tired legs is the athlete's call, MAZ-474): one that leaves no
    # room is stored the same way.
    schedule.blocked_by = {"bike-1": "5@06:00"}
    assert _schedule_from_json(_schedule_to_json(schedule)).blocked_by == schedule.blocked_by


def test_the_week_page_shows_the_skip_and_what_an_activity_counts_as(tmp_path):
    from fastapi.testclient import TestClient
    from signin import sign_in

    from tri_planner.web.app import create_app

    s = _club_athlete(CLUB_RIDE, SQUAD)
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6))
    with TestClient(app) as client:
        sign_in(client)
        app.state.store.save_settings(s)
        # Race week: the hard club ride the day before the race is offered as a skip, under Trade-offs.
        race_week = season(s)[-1]
        page = client.get(f"/week/{race_week.start.isoformat()}").text
        action = f'action="/week/{race_week.start.isoformat()}/activities/'
        assert action in page and "Skip the club ride on Saturday this week" in page
        # The squad's cards say it counts as a swim.
        assert "Counts as a swim" in client.get(f"/week/{season(s)[3].start.isoformat()}").text
