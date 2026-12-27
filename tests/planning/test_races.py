from datetime import date

import pytest
from rules import assert_hard_rules

from tri_planner.core import settings as settings_module
from tri_planner.core.settings import Settings
from tri_planner.planning import races
from tri_planner.planning.plan import season, sessions_for
from tri_planner.planning.planner import day_before, plan_week
from tri_planner.planning.races import (
    FULL,
    HALF,
    OLYMPIC,
    SPRINT,
    Caps,
    Leg,
    RaceType,
    custom_triathlon,
    format_goal,
    format_km,
    parse_goal,
    race_type,
)
from tri_planner.planning.sessions import Phase, Session, Sport, Week


def _for(kind: str, **kw) -> Settings:
    settings = Settings(race_type=kind, **kw)
    lo, hi = race_type(settings).hours
    return settings.model_copy(update={"min_hours": lo, "max_hours": hi})


DISTANCES = ["sprint", "olympic", "70.3", "ironman"]


def test_the_default_race_is_a_70_3_with_the_old_constants(settings):
    race = race_type(settings)
    assert race is HALF
    assert race.caps == Caps(long_ride=240, brick_ride=210, long_run=120, brick_run=40, endurance_swim=90)
    assert race.hours == (settings.min_hours, settings.max_hours)
    assert race.taper(28) == 2 and race.peak(28) == 2


@pytest.mark.parametrize("kind", [*DISTANCES, "custom"])
def test_every_week_of_every_distance_keeps_the_hard_rules(kind):
    settings = _for(kind, custom_legs_km={"swim": 1.0, "bike": 60.0, "run": 15.0})
    previous = None
    for week in season(settings):
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        assert not schedule.dropped, (kind, week.number, [s.name for s in schedule.dropped])
        previous = schedule


@pytest.mark.parametrize(("kind", "taper"), [("sprint", 1), ("olympic", 1), ("70.3", 2), ("ironman", 3)])
def test_taper_length_follows_the_distance(kind, taper):
    weeks = season(_for(kind))
    assert sum(w.phase is Phase.TAPER for w in weeks) == taper
    assert weeks[-1].race_week and weeks[-1].phase is Phase.TAPER


def test_a_short_ironman_plan_tapers_for_two_weeks():
    weeks = season(_for("ironman", plan_start=date(2027, 3, 1)))
    assert len(weeks) < 20
    assert sum(w.phase is Phase.TAPER for w in weeks) == 2


def test_an_ironman_taper_steps_down():
    weeks = season(_for("ironman"))
    taper = [w.hours for w in weeks if w.phase is Phase.TAPER]
    assert taper[0] > taper[1] > taper[2]


@pytest.mark.parametrize("kind", DISTANCES)
def test_long_sessions_stay_under_the_distance_caps(kind):
    settings = _for(kind)
    caps = race_type(settings).caps
    for week in season(settings):
        for s in sessions_for(settings, week):
            if s.sport is Sport.BIKE:
                assert s.minutes <= caps.long_ride, (kind, week.number, s.name)
            if s.sport is Sport.RUN:
                assert s.minutes <= caps.long_run, (kind, week.number, s.name)
            if s.sport is Sport.BRICK:
                assert s.minutes <= caps.brick_ride + caps.brick_run + 5, (kind, week.number, s.name)


def test_longer_races_get_longer_long_sessions():
    order = [SPRINT, OLYMPIC, HALF, FULL]
    for a, b in zip(order, order[1:], strict=False):
        assert a.caps.long_ride < b.caps.long_ride and a.caps.long_run < b.caps.long_run
        assert a.hours[1] < b.hours[1]


def test_shorter_races_give_more_of_the_week_to_the_hard_ride_and_run():
    """`RaceType.race_pace`: the share of a sport's Build and Peak weeks its hard session takes, whichever of the
    phase's sessions the week holds."""

    def race_pace_share(kind: str) -> float:
        settings = _for(kind)
        build = next(w for w in season(settings) if w.phase is Phase.BUILD and not w.recovery)
        sessions = [s for s in sessions_for(settings, build) if s.sport in (Sport.BIKE, Sport.RUN)]
        hard = sum(s.minutes for s in sessions if s.hard and s.key and not s.long)
        return hard / sum(s.minutes for s in sessions)

    assert race_pace_share("sprint") > race_pace_share("70.3") > race_pace_share("ironman")


def test_custom_is_interpolated_from_its_legs():
    same = custom_triathlon(1.9, 90, 21.1)
    assert same.caps == HALF.caps and same.hours == HALF.hours and same.taper(28) == 2

    between = custom_triathlon(1.0, 60, 15)
    assert OLYMPIC.caps.long_ride < between.caps.long_ride < HALF.caps.long_ride
    assert OLYMPIC.caps.long_run < between.caps.long_run < HALF.caps.long_run
    assert OLYMPIC.hours[1] <= between.hours[1] <= HALF.hours[1]

    beyond = custom_triathlon(4, 200, 50)
    assert beyond.caps == FULL.caps and beyond.taper(28) == 3


def test_the_goal_time_splits_into_legs():
    split = HALF.goal_split(5 * 3600 + 45 * 60)
    assert [leg.name for leg, _ in split] == ["Swim", "T1", "Bike", "T2", "Run"]
    assert sum(seconds for _, seconds in split) == 5 * 3600 + 45 * 60
    seconds = dict((leg.name, s) for leg, s in split)
    assert seconds["Bike"] > seconds["Run"] > seconds["Swim"] > seconds["T1"]


def test_race_day_takes_the_goal_time_or_the_typical_time():
    assert HALF.race_minutes(5 * 3600 + 45 * 60) == 345
    assert 300 <= HALF.race_minutes(None) <= 360
    assert SPRINT.race_minutes(None) < OLYMPIC.race_minutes(None) < HALF.race_minutes(None)


def test_goal_and_distance_formats():
    assert parse_goal("5:45:00") == parse_goal("5:45") == 20700
    assert parse_goal(" ") is None
    for bad in ("5h45", "5:75", "abc", "1:2:3:4"):
        with pytest.raises(ValueError):
            parse_goal(bad)
    assert format_goal(20700) == "5:45:00" and format_goal(20700, short=True) == "5:45"
    assert format_goal(20730, short=True) == "5:45:30"
    assert format_km(HALF.km) == "113 km" and format_km(OLYMPIC.km) == "51.5 km"


def test_an_unknown_race_type_is_refused():
    with pytest.raises(ValueError):
        Settings(race_type="marathon")
    with pytest.raises(ValueError):
        Settings(race_type="custom", custom_legs_km={"swim": 0, "bike": 40, "run": 10})


# A race type that is not a triathlon: the plan and the scheduler must not care.


def _run_sessions(race: RaceType, settings: Settings, week: Week) -> list[Session]:
    total = week.hours * 60
    if week.race_week:
        return [Session(id="run-1", sport=Sport.RUN, name="Shakeout", minutes=20)]
    long_run = min(total * 0.3, race.caps.long_run)
    rest = total - long_run
    count = max(1, round(rest / 50))
    sessions = [Session(id="run-1", sport=Sport.RUN, name="Long run", minutes=int(long_run), long=True, key=True)]
    sessions += [
        Session(id=f"run-{i + 2}", sport=Sport.RUN, name="Easy run", minutes=int(rest / count)) for i in range(count)
    ]
    return sessions


TEN_K = RaceType(
    key="10k-test",
    label="10K",
    legs=(Leg("Run", Sport.RUN, 10),),
    hours=(4.0, 6.0),
    library=_run_sessions,
    caps=Caps(long_ride=0, brick_ride=0, long_run=90, brick_run=0),
    taper_weeks=1,
)


def test_settings_know_every_race_distance():
    assert settings_module.RACE_TYPES == tuple(races.REGISTRY)


def test_a_single_sport_race_type_plans_a_season(monkeypatch):
    monkeypatch.setitem(races.REGISTRY, TEN_K.key, TEN_K)
    monkeypatch.setattr(settings_module, "RACE_TYPES", (*settings_module.RACE_TYPES, TEN_K.key))
    settings = Settings(race_type=TEN_K.key, min_hours=4, max_hours=6)
    assert race_type(settings).sports == (Sport.RUN,)
    weeks = season(settings)
    assert sum(w.phase is Phase.TAPER for w in weeks) == 1
    previous = None
    for week in weeks:
        sessions = sessions_for(settings, week)
        assert {s.sport for s in sessions} <= {Sport.RUN, Sport.STRENGTH}
        schedule = plan_week(settings, week, previous_week=previous)
        assert_hard_rules(settings, schedule, day_before(previous))
        previous = schedule


SPORTS = ("swim", "bike", "run")
WEAKNESSES = [[s for i, s in enumerate(SPORTS) if mask >> i & 1] for mask in range(8)]
DISTANCES = [
    *races.TRIATHLONS,
    custom_triathlon(0.4, 10, 2.5),
    custom_triathlon(1, 60, 15),
    custom_triathlon(5, 250, 50),
]


@pytest.mark.parametrize("race", DISTANCES, ids=lambda r: f"{r.key}-{r.km:g}")
@pytest.mark.parametrize("weaker", WEAKNESSES, ids=lambda w: "+".join(w) or "none")
def test_every_distance_and_weakness_splits_into_100_percent(race, weaker):
    balanced = race.suggested_split([])
    split = race.suggested_split(weaker)
    for group, percents in split.items():
        assert sum(percents) == 100 and min(percents) > 0, (group, percents)
        for i, sport in enumerate(race.sports):
            if 0 < len(weaker) < 3 and sport.value in weaker:
                assert percents[i] > balanced[group][i]
            elif 0 < len(weaker) < 3:
                assert percents[i] < balanced[group][i]
            else:
                assert percents[i] == balanced[group][i]


def test_a_weaker_sport_gets_about_four_points():
    split = HALF.suggested_split(["swim"])
    assert split[races.SplitGroup.BASE] == (24, 44, 32)
    assert HALF.suggested_split(["swim", "bike"])[races.SplitGroup.BASE] == (24, 50, 26)


def test_longer_races_lean_on_the_bike():
    bike = [r.suggested_split([])[races.SplitGroup.BUILD][1] for r in races.TRIATHLONS]
    assert bike == sorted(bike)


def test_custom_at_a_standard_distance_has_its_split():
    for race in races.TRIATHLONS:
        legs = [leg.km for leg in race.legs if leg.sport is not None]
        assert custom_triathlon(*legs).suggested_split([]) == race.suggested_split([])


def test_the_athletes_own_split_wins_row_by_row():
    settings = Settings(weaker_sports=["run"], split_build=(0.1, 0.6, 0.3))
    race = race_type(settings)
    split = race.sport_split(settings)
    assert split[races.SplitGroup.BUILD] == (10, 60, 30)
    assert split[races.SplitGroup.BASE] == race.suggested_split(["run"])[races.SplitGroup.BASE]
    build = next(w for w in season(settings) if w.phase is Phase.BUILD)
    assert race.shares(settings, build.phase) == {Sport.SWIM: 0.1, Sport.BIKE: 0.6, Sport.RUN: 0.3}
    assert race.own_split(Settings()) is None


def test_a_split_that_does_not_add_up_is_refused():
    with pytest.raises(ValueError):
        Settings(split_base=(0.5, 0.5, 0.5))


def test_settings_from_before_weaker_sports_keep_their_split():
    old = Settings().model_dump(mode="json")
    del old["weaker_sports"], old["strength_sessions"], old["strength_split"]
    old.update(split_base=[0.24, 0.48, 0.28], split_build=[0.2, 0.52, 0.28], split_peak=[0.18, 0.52, 0.3])
    old["strength_style"] = "one_upper"
    settings = Settings.model_validate(old)
    assert settings.weaker_sports == ["swim", "bike"]
    assert race_type(settings).sport_split(settings)[races.SplitGroup.BASE] == (24, 48, 28)
    assert settings.strength_split.value == "upper_lower" and settings.strength_sessions == 3

    old.update(split_base=[0.3, 0.4, 0.3], strength_style="full_body")
    settings = Settings.model_validate(old)
    assert settings.weaker_sports == [] and settings.split_base == (0.3, 0.4, 0.3)
    assert settings.strength_split.value == "full_body"
