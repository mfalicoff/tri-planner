"""The design scenario: a throwaway instance holding the invented data the design mockups show.

The mockups in docs/design/screens/ follow one generic athlete training for "Lakeshore 70.3" on June 13, 2027,
living in "Springfield": 74 kg, FTP 245 W, run threshold 4:45 /km, swim CSS 1:52 /100 m, threshold heart rate
168. The design date is Tuesday, February 23, 2027 (week 13 of 28, Base). Everything here is read from the
mockups and invented: no real person's data.

``seed(path, variant)`` fills a new SQLite database through the app's own store and importers. A variant is a
state some mockup shows that the base data doesn't (no data sources yet, red readiness, a key about to expire...).
The weeks the mockups draw (13, 15 and 16) are stored exactly as drawn; the other weeks are solved by the app's
scheduler, with one solver worker so the result is the same on every run.

The example week: the scenarios marked ``example`` don't store week 13 as drawn. The scheduler solves it like every
other week, with one solver worker and a fixed seed (``EXAMPLE_SEED``), so the drawings and the Design parity
capture share one week that is the app's own: a draft or another re-plan of it moves only what the change makes it
move. ``uv run scripts/design_scenario.py week example`` prints it, as the drawings draw it.

``SCENARIOS`` says, for each variant, the day and time the app is shown at (``design_parity.py`` freezes the
clock there).
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import statistics
import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from ortools.sat.python import cp_model

from tri_planner.core.secret_box import secret_box_from_env
from tri_planner.core.settings import (
    DAY_FULL,
    ActivityIntensity,
    ActivitySport,
    ActivityTime,
    Commute,
    Direction,
    Facility,
    FacilityHours,
    LegCourse,
    Location,
    OtherActivity,
    Penalties,
    RaceCourse,
    ReadinessThresholds,
    Routine,
    RunLimit,
    Settings,
    SlotName,
    TuneUpRace,
    Window,
    parse_clock,
    parse_ranges,
)
from tri_planner.core.wording import format_clock
from tri_planner.planning import (
    calendars,
    conditions,
    solver,
    week_types,
)
from tri_planner.planning.activity import PLANNED_EFFORT, Activity, SessionLog
from tri_planner.planning.decisions import Decision, Option, from_dict
from tri_planner.planning.easier import easy_version
from tri_planner.planning.plan import season
from tri_planner.planning.planner import (
    BODY_WEIGHT,
    Away,
    AwayThing,
    BlockedTime,
    Change,
    ChangeKind,
    DraftMove,
    Occurrence,
    Rule,
    WeekEdits,
    plan_week,
    week_windows,
)
from tri_planner.planning.sessions import Intensity, Session, Sport, Week, monday_of
from tri_planner.planning.week_types import FixedEvent, FixedKind, Leg, Placement, Schedule
from tri_planner.replanning import (
    calendar_sync,
    forecast_replan,
    notices,
    service,
)
from tri_planner.sending import calendar_feed, notifications, send_workouts
from tri_planner.sources import (
    garmin,
    health_import,
    macrofactor,
    race_forecast,
    weather,
)
from tri_planner.sources.health_import import NutritionDay
from tri_planner.storage import race_plan_saved
from tri_planner.storage.store import Feel, HealthDay, JobRun, Store
from tri_planner.training import nutrition, readiness
from tri_planner.web import review_view
from tri_planner.web import setup as first_run

TZ = ZoneInfo("America/Toronto")
PASSWORD = "design-parity-only"  # signs the capture browser in; the instance is thrown away
WEEK_13 = date(2027, 2, 22)
WEEK_14 = date(2027, 3, 1)
WEEK_15 = date(2027, 3, 8)
WEEK_16 = date(2027, 3, 15)
AM, MID, PM = SlotName.AM, SlotName.MID, SlotName.PM


@dataclass(frozen=True)
class Scenario:
    """When the app is shown: the athlete's local date and time. ``set_up`` False leaves first-run setup to do."""

    now: datetime
    set_up: bool = True
    # Week 13 is the example week, solved by the scheduler (``EXAMPLE_SEED``), rather than the week drawn by hand.
    example: bool = False
    # The server's environment, for what only the server sets.
    env: dict[str, str] = field(default_factory=dict)

    @property
    def today(self) -> date:
        return self.now.date()


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), TZ)


# An identity provider to sign in with, invented: nothing listens at its address.
SSO = {
    "TRI_PLANNER_OIDC_ISSUER": "https://127.0.0.1:1",
    "TRI_PLANNER_OIDC_CLIENT_ID": "tri-planner",
    "TRI_PLANNER_OIDC_CLIENT_SECRET": "not-a-real-secret",
    "TRI_PLANNER_OIDC_NAME": "Pocket ID",
    "TRI_PLANNER_OIDC_ALLOWED_SUBJECTS": "athlete",
    "TRI_PLANNER_PUBLIC_URL": "https://tri.example.com",
}

SCENARIOS: dict[str, Scenario] = {
    # Tuesday, February 23, 2027, 7:30: the design date. Most screens.
    "base": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date, on a server with an identity provider; with the password off; and with nobody listed.
    "sso": Scenario(_at(date(2027, 2, 23), 7, 30), env=SSO),
    "sso-only": Scenario(_at(date(2027, 2, 23), 7, 30), env={**SSO, "TRI_PLANNER_PASSWORD_SIGN_IN": "0"}),
    "sso-off": Scenario(_at(date(2027, 2, 23), 7, 30), env={**SSO, "TRI_PLANNER_OIDC_ALLOWED_SUBJECTS": ""}),
    # Wednesday the 24th after a bad night: red readiness.
    "low-readiness": Scenario(_at(date(2027, 2, 24), 6, 0)),
    # The design date, after Thursday's windows changed for the week (Week, windows-changed).
    "windows-changed": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date, away Wednesday to Friday with running outdoors and a treadmill (Week, away-week).
    "away-week": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with a draft week open: strength moved to Thursday after the swim, the long run to Saturday
    # (Week, draft, apply and discard); and a third move the draft couldn't keep (not-kept).
    "draft": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "not-kept": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with the phone's draft: the sweet-spot intervals moved to Sunday evening (Week on a phone,
    # draft and draft-review).
    "draft-phone": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Saturday the 27th, the long ride.
    "long-day": Scenario(_at(date(2027, 2, 27), 7, 0)),
    # Monday, March 8: week 15, two hockey tournaments and an away weekend.
    "overfull": Scenario(_at(date(2027, 3, 8), 7, 30)),
    # Monday, March 15: week 16, a recovery and test week starting with a rest day.
    "rest-day": Scenario(_at(date(2027, 3, 15), 7, 30)),
    # The design date at 13:30 with today's food so far, and nothing logged on February 11 (Nutrition).
    "nutrition": Scenario(_at(date(2027, 2, 23), 13, 30)),
    # No nutrition source connected.
    "no-nutrition": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with a commute: running or riding to the office (Settings, Week, Today and Session details,
    # commute); Tuesday's run is 15 to work and 25 in the evening, Thursday's is the commute both ways.
    "commute": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Thursday the 25th, 7:45, the threshold swim done: the commute is the day's whole run (Today, commute-whole).
    "commute-whole": Scenario(_at(date(2027, 2, 25), 7, 45)),
    # The design date with commutes that can't happen: Tuesday's skipped, Thursday's in freezing rain (Week,
    # commute-off).
    "commute-off": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Health with partial data: nothing from last night, a week without the watch, no stress or SpO2.
    "partial": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Monday, November 30, 2026: the plan's first day, with no data sources at all.
    "no-sources": Scenario(_at(date(2026, 11, 30), 7, 30)),
    # The Garmin key expires in 14 days: Tuesday, November 16, 2027, week 3 of the next season (KEY_SEASON).
    "key-expiring": Scenario(_at(date(2027, 11, 16), 7, 30)),
    # Garmin sync failing since 9:00.
    "sync-failing": Scenario(_at(date(2027, 2, 23), 11, 30)),
    # The design date with a crowded Monday evening: the strength session and two synced activities that weren't
    # planned, one of them before the window opens (the Week page stacks them all; no design draws this state).
    "crowded": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # A new instance: first-run setup, nothing saved yet.
    "setup": Scenario(_at(date(2026, 11, 26), 20, 0), set_up=False),
    # The same, running limited after an injury (setup step-3-running), and a pool open some days, no gym and home
    # training hours (setup step-5-days).
    "setup-running": Scenario(_at(date(2026, 11, 26), 20, 0), set_up=False),
    "setup-days": Scenario(_at(date(2026, 11, 26), 20, 0), set_up=False),
    # The same, with 15 minutes from home to the pool and the gym, one sports centre, and no indoor track (setup
    # step-5-travel).
    "setup-travel": Scenario(_at(date(2026, 11, 26), 20, 0), set_up=False),
    # The design date with a pool open some days, no gym, an indoor track two evenings and home training hours
    # (Settings, facilities); and with running limited since this week's Monday (Settings, running-limit).
    "facilities": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The same facilities with open water on Wednesday evenings and weekend mornings (Settings, open-water).
    "open-water": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "running-limit": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with a Saturday club ride that counts as riding and a swim squad that counts as swimming, next
    # to the hockey game (Settings, other-sport; setup step-6-sport from its own setup scenario).
    "other-sport": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "setup-sport": Scenario(_at(date(2026, 11, 26), 20, 0), set_up=False),
    # The design date with the race's course and weather filled in, the bike's hills from a GPX file of one lap
    # (Settings, race; Season, course).
    "course": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with three races on the way to the main one (Other races).
    "tune-ups": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Tuesday of race week, June 8, 2027 (Race day): the course, race day's forecast and a 7:30 start; a hot forecast;
    # and an athlete with no goal, thresholds, weight, course or start time.
    "race-day": Scenario(_at(date(2027, 6, 8), 7, 30)),
    "race-day-hot": Scenario(_at(date(2027, 6, 8), 7, 30)),
    "race-day-empty": Scenario(_at(date(2027, 6, 8), 7, 30)),
    # The design date with the calendar link on, its invented token, last fetched at 6:58 (Settings, calendar-on and
    # calendar-regenerate).
    "calendar": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with easy and long runs allowed outdoors after dark, and Thursday evening an easy run at 18:30,
    # after the 17:58 sunset (Settings, runs-after-dark; Session details, after-dark).
    "after-dark": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # No data source: the athlete logs by hand. Tuesday 9:10, the morning's swim logged, the run not yet.
    "logged": Scenario(_at(date(2027, 2, 23), 9, 10)),
    # The same, with the run logged at 8:02: 35 of 40 minutes at effort 6.
    "logged-run": Scenario(_at(date(2027, 2, 23), 9, 10)),
    # The design date with Show planner details on and the commute: week 14 planned with its details (Planner
    # details, default); week 13, drawn rather than planned, has none (Planner details, missing).
    "details": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Tuesday 9:10: Monday's technique swim was missed (the pool was closed) and rowed instead at 12:15; this
    # morning's easy run was a ride on the trainer at 7:05. Neither is planned yet (Week, link; Session details, link;
    # Today, unplanned); then the athlete linked each to its session (Week, Session details and Today, linked).
    "link": Scenario(_at(date(2027, 2, 23), 9, 10)),
    "linked": Scenario(_at(date(2027, 2, 23), 9, 10)),
    # The same morning with recordings to read (Workout stats): Tuesday's endurance swim as the watch recorded it, and
    # Monday evening's hilly ride, which nothing planned; and Sunday's hilly run, its heart rate missing at the start.
    "workout": Scenario(_at(date(2027, 2, 23), 9, 10)),
    # The same with streets behind the ride's route, from an invented map service (`STREET_TILE`).
    "workout-streets": Scenario(
        _at(date(2027, 2, 23), 9, 10), env={"TRI_PLANNER_MAP_TILES": "https://tiles.invalid/{z}/{x}/{y}.png"}
    ),
    # The design date after threshold swims off their targets (Today: new-paces); with the slow ones on days that
    # explain them (paces-explained); and once the athlete used the new CSS (paces-used).
    "new-paces": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "paces-explained": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "paces-used": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date after a good night, well fuelled, with two hard rides on target that felt easy (Today: step-up);
    # and once the athlete took the bigger set (step-up-used).
    "step-up": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "step-up-used": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The same morning with the swims of the last three weeks mostly missed (Today: behind); once the athlete gave
    # swimming priority (behind-used); and with the runs missed instead, held to what was done (behind-run).
    "behind": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "behind-used": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "behind-run": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with what the season's runs and rides say about the aerobic base (Health, aerobic); and with too
    # few runs to say, and rides without power (Health, aerobic-few).
    "aerobic": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "aerobic-few": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with a year of key sessions, fewer of them on target after short nights (Health, patterns); and
    # with the plan's own twelve weeks and no nutrition source (Health, patterns-few).
    "patterns": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "patterns-few": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with how hard the season's training was (Season, intensity): easy rides lately too hard; and with
    # little of it recorded (Season, intensity-few).
    "intensity": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "intensity-few": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The design date with how Tuesday's endurance swim felt: an effort well above an easy swim's, typed over the
    # watch's, and a note (Session details, felt).
    "felt": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The same swim with only the effort given on the watch (Session details, felt-watch).
    "felt-watch": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Monday, March 1: week 13 is over, its key sessions on target, off it and partly
    # done, with an extra ride on Friday (Week
    # review, default); Today that morning, before the review was opened (Week review, today); and the same week
    # without a data source, some of it logged by hand (Week review, no-source).
    "review": Scenario(_at(date(2027, 3, 1), 7, 30)),
    "review-today": Scenario(_at(date(2027, 3, 1), 7, 30)),
    "review-logged": Scenario(_at(date(2027, 3, 1), 7, 30)),
    # The design date with the example week: week 13 as the scheduler solves it, not as drawn (see the module's
    # docstring). The designs move to it state by state.
    "example": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    # The design date with three decisions in week 13: the hard sessions from Wednesday to Friday after Tuesday's
    # game (Your call: week, decide and today); then all accepted as planned (decided).
    "decisions": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "decided": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Week 15 as in overfull, the two sessions with no place asked about (Your call, no-place).
    "no-place": Scenario(_at(date(2027, 3, 8), 7, 30)),
    # The example week after the athlete's changes, each made through the app's own pages and forms: Thursday's
    # windows (no morning, the evening from 19:00), away Wednesday to Friday, the commute in Settings and Tuesday's
    # commute skipped, and a draft (Week's windows-changed, away-week, commute, commute-off, draft and not-kept).
    "example-windows-changed": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-away-week": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    # The pool closed on Friday and the gym on holiday hours on Sunday, this week only (Week's opening hours).
    "example-hours": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-commute": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-commute-off": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-draft": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-not-kept": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-swim-moved": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-added": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    # The example week at 9:10: Monday's technique swim rowed instead at 12:15 and the long run ridden on the trainer
    # at 7:05, nothing planned at those times (Week, link); then each linked to its session (Week, linked).
    # Notifications on, the last one sent yesterday evening; and refused by the server (Notifications, on and failing).
    "notify-on": Scenario(_at(date(2027, 2, 23), 7, 30)),
    "notify-failing": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # A token for an agent made on the page (it needs a database of its own).
    "agents-new": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # Both tokens for agents in use: one read this morning, the other gave swimming priority on Sunday.
    "agents": Scenario(_at(date(2027, 2, 23), 7, 30)),
    # The example week with two of the athlete's calendars added this morning: a busy Thursday evening and Saturday
    # morning, Tuesday's hockey from the team's calendar and dinner on Friday (Your calendars, week and hide). Then
    # Friday's dinner hidden, and the team's calendar failing since (hidden, connected).
    "example-calendars": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-calendar-hidden": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-link": Scenario(_at(date(2027, 2, 23), 9, 10), example=True),
    "example-linked": Scenario(_at(date(2027, 2, 23), 9, 10), example=True),
    # The example week with days off: ill from Tuesday, after the morning run (Today and Week, ill); ill since Friday
    # and back on Tuesday, easing back in (Today, easing-back).
    "example-ill": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    "example-ill-back": Scenario(_at(date(2027, 2, 23), 7, 30), example=True),
    # Monday, March 8 with the example weeks: week 15 solved with two hockey tournaments and an away weekend.
    "example-overfull": Scenario(_at(date(2027, 3, 8), 7, 30), example=True),
}


def _agents(store: Store, now: datetime) -> None:
    from tri_planner.web import agent_access as access

    access.ensure_tables(store)
    sunday = _at(date(2027, 2, 21), 18, 5)
    this_morning = _at(date(2027, 2, 23), 7, 12)
    for scope, last4, used in ((access.Scope.READ, "x4Kd", this_morning), (access.Scope.CHANGE, "m9Rt", sunday)):
        access.new_token(store, scope, now)
        store.db.execute("update agent_tokens set last4 = ? where name = ?", (last4, scope.value))
        access.used(store, scope, used)
    access.changed(store, "Swimming has priority until March 21", sunday)


# Settings: the Settings mockup's values


def _w(name: str, start: str, end: str) -> Window:
    return Window(name=name, start=parse_clock(start), end=parse_clock(end))


# The design's athlete works 9 to 5: two windows a day, a short Friday morning, longer weekend windows.
ROUTINE = Routine(
    weekdays=[_w("Morning", "5:45", "8:30"), _w("Evening", "17:30", "21:00")],
    weekends=[_w("Morning", "7:00", "12:00"), _w("Evening", "16:00", "20:00")],
    days={4: [_w("Morning", "5:45", "7:00")]},
)


HOCKEY_GAME = OtherActivity(
    id="hockey-game",
    name="Hockey game",
    intensity=ActivityIntensity.HARD,
    legs=True,
    minutes=90,
    times=[ActivityTime(weekday=1, start=time(19, 30))],
)
HOCKEY_PRACTICE = OtherActivity(
    id="hockey-practice",
    name="Hockey practice",
    intensity=ActivityIntensity.MODERATE,
    legs=True,
    minutes=75,
    times=[ActivityTime(weekday=3, start=time(20, 0))],
)
CLIMBING = OtherActivity(id="climbing", name="Climbing", intensity=ActivityIntensity.EASY, minutes=60)
# Other activities that count as a sport (Settings other-sport, setup step-6-sport).
CLUB_RIDE = OtherActivity(
    id="club-ride",
    name="Club ride",
    intensity=ActivityIntensity.HARD,
    legs=True,
    minutes=180,
    sport=ActivitySport.BIKE,
    times=[ActivityTime(weekday=5, start=time(6, 0))],
)
SWIM_SQUAD = OtherActivity(
    id="swim-squad",
    name="Masters swim squad",
    intensity=ActivityIntensity.MODERATE,
    minutes=75,
    sport=ActivitySport.SWIM,
    times=[ActivityTime(weekday=1, start=time(5, 30)), ActivityTime(weekday=3, start=time(5, 30))],
)
TOURNAMENT = OtherActivity(
    id="hockey-tournament", name="Hockey tournament", intensity=ActivityIntensity.HARD, legs=True, minutes=180
)


def settings() -> Settings:
    return Settings(
        race_name="Lakeshore 70.3",
        race_date=date(2027, 6, 13),
        race_type="70.3",
        goal_seconds=5 * 3600 + 45 * 60,
        plan_start=date(2026, 11, 30),
        min_hours=10,
        max_hours=15,
        split_base=(0.24, 0.48, 0.28),
        split_build=(0.20, 0.52, 0.28),
        split_peak=(0.18, 0.52, 0.30),
        routine=ROUTINE,
        max_sessions_per_day=3,
        facilities={
            Facility.POOL: FacilityHours(
                weekdays=parse_ranges("6:00–8:30, 11:30–13:30"), weekends=parse_ranges("8:00–12:00")
            ),
            Facility.GYM: FacilityHours(weekdays=parse_ranges("5:30–22:00"), weekends=parse_ranges("7:00–20:00")),
            Facility.TRACK: FacilityHours(weekdays=parse_ranges("6:00–9:00, 17:00–21:00"), weekends=[]),
        },
        activities=[HOCKEY_GAME, HOCKEY_PRACTICE, CLIMBING],
        strength_sessions=3,
        outdoor_ride_months=(4, 10),
        home_trainer=True,
        home_treadmill=True,
        penalties=Penalties(
            key_after_game=4,
            hard_back_to_back=5,
            strength_on_easy_day=3,
            long_on_weekday=3,
            third_session=2,
            indoor=1,
            moved=1,
            # The mockups' athlete runs in the dark (the designs predate daylight): Tuesday's 7:15 run in February.
            outdoors_after_dark=0,
        ),
        timezone="America/Toronto",
        location=Location(name="Springfield", latitude=44.6, longitude=-79.4),
        body_weight_kg=74,
        ftp_w=245,
        threshold_hr=168,
        run_threshold_s_per_km=4 * 60 + 45,
        swim_css_s_per_100m=60 + 52,
        thresholds_updated=date(2027, 2, 21),
        readiness=READINESS,
    )


# Running limited after an injury since week 13's Monday (Settings, running-limit; setup step-3-running from its own
# day): the longest run 20 minutes, 4 minutes running and 1 walking.
RUN_LIMIT = RunLimit(longest_minutes=20, run_minutes=4, walk_minutes=1, since=WEEK_13)

# A pool open Monday, Wednesday and Friday mornings and Saturday, no gym, and the trainer and treadmill at home within
# quiet hours (setup step-5-days).
FACILITY_DAYS = {
    "facilities": {
        Facility.POOL: FacilityHours.from_text("Mon, Wed, Fri 6:00–7:30", "Sat 8:00–10:00"),
        Facility.GYM: FacilityHours(),
        Facility.TRACK: FacilityHours(),
    },
    "home_trainer": True,
    "home_treadmill": True,
    "home_hours": FacilityHours.from_text("7:00–21:00", "8:00–21:00"),
}


def _facilities_settings() -> dict:
    """Settings, facilities: as setup step-5-days, with an indoor track on Tuesday and Thursday evenings, 10 minutes
    from home like the pool."""
    track = FacilityHours.from_text("Tue, Thu 17:00–21:00", "")
    travel = {Facility.POOL: 10, Facility.TRACK: 10}
    return {
        **FACILITY_DAYS,
        "facilities": {**FACILITY_DAYS["facilities"], Facility.TRACK: track},
        "travel_minutes": travel,
    }


# Setup step-5-travel: the pool and the gym at one sports centre 15 minutes away, no indoor track.
SETUP_TRAVEL = {
    "travel_minutes": {Facility.POOL: 15, Facility.GYM: 15},
    "same_building": [(Facility.POOL, Facility.GYM)],
}


# The weeks the mockups draw


def _s(sid: str, sport: Sport, name: str, minutes: int, intensity=Intensity.EASY, key=False, long=False, legs=False):
    return Session(sid, sport, name, minutes, intensity, key=key, long=long, legs=legs)


# Where a session goes when a week only needs it in a part of the day: the window and the start time.
WHERE = {
    (False, AM): ("Morning", time(6)),
    (False, MID): ("Morning", time(7, 15)),
    (False, PM): ("Evening", time(18)),
    (True, AM): ("Morning", time(8)),
    (True, MID): ("Morning", time(11)),
    (True, PM): ("Evening", time(16)),
}


def _p(session: Session, day: int, at, indoor: bool, minutes: int | None = None, **kw) -> Placement:
    """``at`` is a part of the day (``AM``, ``MID``, ``PM``) or the window and start time ("Evening", "17:45")."""
    window, start = WHERE[(day >= 5, at)] if isinstance(at, SlotName) else (at[0], parse_clock(at[1]))
    return Placement(session, day, window, start, minutes or session.minutes, indoor, minutes is not None, **kw)


HARD = Intensity.HARD
SWIM, BIKE, RUN, STRENGTH = Sport.SWIM, Sport.BIKE, Sport.RUN, Sport.STRENGTH


def week_13() -> tuple[Schedule, WeekEdits]:
    """Week 13 as the Week, Today and Session details mockups draw it."""
    game = FixedEvent(1, time(19, 30), 90, FixedKind.ACTIVITY, "Hockey game", ActivityIntensity.HARD, legs=True)
    busy = FixedEvent(3, time(17, 30), 90, FixedKind.BLOCKED, "Busy")
    placements = [
        _p(_s("swim-1", SWIM, "Technique and drills", 45), 0, ("Morning", "6:00"), True),
        _p(_s("strength-1", STRENGTH, "Strength: full body", 60, legs=True), 0, ("Evening", "17:45"), True),
        _p(_s("swim-2", SWIM, "Endurance swim", 60), 1, ("Morning", "6:00"), True),
        _p(_s("run-3", RUN, "Easy run with strides", 40), 1, ("Morning", "7:15"), False),
        _p(_s("strength-2", STRENGTH, "Strength: full body", 60, legs=True), 2, ("Morning", "6:00"), True),
        _p(_s("bike-2", BIKE, "Sweet-spot intervals", 75, HARD, key=True), 2, ("Evening", "18:00"), True),
        _p(_s("swim-3", SWIM, "Threshold swim (CSS)", 60, HARD, key=True), 3, ("Morning", "6:00"), True),
        _p(_s("bike-3", BIKE, "Cadence and recovery", 60), 3, ("Evening", "19:15"), True),
        _p(
            _s("run-2", RUN, "Hill repeats", 50, HARD),
            4,
            ("Morning", "6:00"),
            True,
            weather_change="Friday: hill repeats moved to the treadmill",
            weather_reason="Freezing rain forecast 6–9 am.",
        ),
        _p(_s("bike-1", BIKE, "Long ride", 180, key=True, long=True), 5, ("Morning", "8:00"), True),
        _p(_s("run-1", RUN, "Long run", 95, key=True, long=True), 6, ("Morning", "8:00"), False),
        _p(_s("strength-3", STRENGTH, "Strength: full body", 45, legs=True), 6, ("Morning", "10:00"), True),
    ]
    schedule = Schedule(
        week_start=WEEK_13,
        placements=placements,
        fixed=[game, busy],
        dropped=[],
        tradeoffs=[
            "Sweet-spot intervals are the day after the hockey game: no other evening is free.",
            "Tuesday is at your limit of 3 sessions a day: swim, run and the game.",
            "Long ride on the trainer: rides stay indoors until April.",
        ],
        cost=0,
        optimal=True,
    )
    edits = WeekEdits(
        activities=[Occurrence(activity="hockey-game", weekday=1, start=time(19, 30))],
        blocked=[BlockedTime(weekday=3, start=time(17, 30), end=time(19))],
        changes=[
            Change(
                rule=Rule.READINESS,
                kind=ChangeKind.EASIER,
                reason="Readiness was yellow two days running.",
                session="run-3",
                weekday=1,
                window="Morning",
                start=time(7, 15),
                indoor=False,
                was="tempo run (40 min, hard)",
            )
        ],
    )
    return schedule, edits


# The example week: week 13 solved by the scheduler with one worker and this seed. Of the week's equally good
# solves, seed 3 puts every session in the morning but the ones that can't go there, the long ride on Saturday and
# the sweet-spot intervals on Sunday, and like the drawn week misses Monday's technique swim.
EXAMPLE_SEED = 32


def example_edits() -> WeekEdits:
    """Week 13's edits for the example week: the hockey game on Tuesday and Thursday's busy time. The changes the
    app makes come from the app, in the scenarios that show them."""
    _, edits = week_13()
    return WeekEdits(activities=edits.activities, blocked=edits.blocked)


class _Form(HTMLParser):
    """The fields a browser posts from the form with ``action`` on a page: each input's value (a checkbox or radio
    only when checked) and each select's chosen option."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action, self.inside, self.select, self.fields = action, False, None, {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("action") == self.action and not self.fields
        elif not self.inside or "name" not in a and tag != "option":
            return
        elif tag == "input" and a.get("type") not in ("submit", "button"):
            if a.get("type") not in ("checkbox", "radio") or "checked" in a:
                self.fields[a["name"]] = a.get("value") or ("on" if a.get("type") == "checkbox" else "")
        elif tag == "select":
            self.select = a["name"]
        elif tag == "option" and self.select and ("selected" in a or self.select not in self.fields):
            self.fields[self.select] = a.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None


@contextmanager
def _the_app(path: str | Path):
    """The app on the scenario's database, signed in, for a change made the way the athlete makes it: the page's
    own form, posted. Run it with the clock frozen at the scenario's time."""
    from fastapi.testclient import TestClient

    from tri_planner.web.app import create_app

    def no_network(lat, lon):
        raise RuntimeError("no network in the design scenario")

    app = create_app(path, run_jobs=False, geocode=lambda name: None, forecast_fetch=no_network)
    with TestClient(app) as client:
        client.app.state.auth.failure_delay = 0
        r = client.post("/sign-in", data={"password": PASSWORD}, follow_redirects=False)
        assert r.status_code == 303, r.text
        yield client


def _post_form(client, page: str, action: str, change: dict[str, str | None]) -> None:
    """Open ``page``, take the form posting to ``action`` as it is, apply ``change`` (None unticks or clears a
    field) and post it, as the athlete's Save does."""
    form = _Form(action)
    # Without the rows a script adds from a <template>: they are not fields of the form as it is posted.
    form.feed(re.sub(r"<template\b.*?</template>", "", client.get(page).text, flags=re.S))
    assert form.fields, f"no form for {action} on {page}"
    fields = {**form.fields, **change}
    r = client.post(action, data={k: v for k, v in fields.items() if v is not None})
    assert r.status_code == 200 and "Not saved" not in r.text, r.text[:2000]


def example_thursday_windows(client) -> None:
    """Thursday's windows for this week: no morning, the evening from 19:00 (Week, windows-changed)."""
    week = f"/week/{WEEK_13.isoformat()}"
    change = {"w3_0_removed": "on", "w3_1_start": "19:00", "save": "1"}
    _post_form(client, f"{week}?times=windows&day=3", f"{week}/times", change)


def example_away(client) -> None:
    """Away Wednesday to Friday, running outdoors and a treadmill there, a Hotel window 6:00–7:00 instead of the
    usual windows (Week, away-week)."""
    week = f"/week/{WEEK_13.isoformat()}"
    change = {
        "there_run_outdoors": "1",
        "there_treadmill": "1",
        "w_0_removed": "on",
        "w_1_removed": "on",
        "to": "4",
        "new_name": "Hotel",
        "new_start": "6:00",
        "new_end": "7:00",
    }
    _post_form(client, f"{week}?edit=2&away=1", f"{week}/away/2", change)


def example_hours(client) -> None:
    """The pool closed on Friday and the gym open 14:00–18:00 on Sunday, for this week only, in one save (Week's
    opening hours, changed)."""
    week = f"/week/{WEEK_13.isoformat()}"
    change = {"h4_pool_0_removed": "on", "h4_pool_1_removed": "on", "h6_gym_0_start": "14:00", "h6_gym_0_end": "18:00"}
    _post_form(client, f"{week}?times=hours&day=4", f"{week}/times", {**change, "save": "1"})


def example_skip_commute(client) -> None:
    """Wednesday's commute skipped from the Week page (Week, commute-off)."""
    r = client.post(f"/week/{WEEK_13.isoformat()}/commute/2/skip", data={})
    assert r.status_code == 200, r.text[:2000]


def _drag(client, key: str, day: int, where: str) -> None:
    """A session dropped in the draft, as the Week page's drag or Move… posts it: ``where`` is a window and a start
    ("Evening@17:30")."""
    r = client.post(f"/week/{WEEK_13.isoformat()}/draft/move", data={"key": key, "day": str(day), "where": where})
    assert r.status_code == 200 and "Not saved" not in r.text, r.text[:2000]


def example_draft(client) -> None:
    """The draft the Week mockups draw: the long ride to Sunday morning, where the sweet-spot intervals were (the app
    moves them to Saturday), and Wednesday's swim to Thursday morning (Week, draft, apply and discard)."""
    _drag(client, "s:bike-1", 6, "Morning@7:00")
    _drag(client, "s:swim-2", 3, "Morning@6:00")


def example_added(client) -> None:
    """An easy run of 45 minutes added on Saturday at 16:00, on top of the plan (Add a session, added)."""
    form = {"add": "5@16:00", "sport": "run", "minutes": "45", "workout": "Easy run"}
    r = client.post(f"/week/{WEEK_13.isoformat()}/added", data=form)
    assert r.status_code == 200 and "banner-bad" not in r.text, r.text[:2000]


def example_swim_moved(client) -> None:
    """A draft of one move: Wednesday's swim to Thursday morning (Week by the hour on a phone, draft)."""
    _drag(client, "s:swim-2", 3, "Morning@6:00")


def example_not_kept(client) -> None:
    """The draft, Thursday's strength placed on Wednesday evening, and Sunday's strength put on Thursday morning,
    next to it: the re-plan can't keep that, and says why (Week, not-kept). Dragging refuses the last move straight
    away (the placed strength stays where it is), so it is written into the draft as a page drawn before the
    strength was placed would post it."""
    from tri_planner.replanning import draft

    example_draft(client)
    _drag(client, "s:strength-3", 2, "Evening@17:30")
    store = client.app.state.store
    week = next(w for w in season(store.settings()) if w.start == WEEK_13)
    scenario = SCENARIOS["example-not-kept"]
    current, _ = draft.current(store, week, scenario.today)
    was = next(p for p in store.schedule(WEEK_13).placements if p.session.id == "strength-2")
    current.moves.append(
        DraftMove(
            session="strength-2",
            weekday=3,
            window="Morning",
            start=time(7, 15),
            from_weekday=was.day,
            from_start=was.start,
        )
    )
    draft._save(store, week, current, scenario.today, scenario.now)


def example_ill(client) -> None:
    """Ill from Tuesday, after the morning's run."""
    client.post("/break/start", data={"kind": "ill", "day": "2027-02-23", "back": "today"}).raise_for_status()


def example_ill_back(client) -> None:
    """Ill from Friday to Monday, back on Tuesday."""
    client.post("/break/start", data={"kind": "ill", "day": "2027-02-19", "back": "today"}).raise_for_status()
    client.post("/break/end", data={"day": "2027-02-23", "back": "today"}).raise_for_status()


EXAMPLE_CHANGES = {
    "example-ill": example_ill,
    "example-ill-back": example_ill_back,
    "example-windows-changed": example_thursday_windows,
    "example-away-week": example_away,
    "example-hours": example_hours,
    "example-commute-off": example_skip_commute,
    "example-draft": example_draft,
    "example-not-kept": example_not_kept,
    "example-swim-moved": example_swim_moved,
    "example-added": example_added,
}


def thursday_windows(schedule: Schedule, edits: WeekEdits) -> None:
    """Week 13 after Thursday's windows changed for the week: no morning, the evening from 19:00 (the busy time
    before it folded into the window's start). The threshold swim moved to 19:00 and the cadence ride got shorter."""
    edits.windows[3] = [_w("Evening", "19:00", "21:00")]
    edits.replaced_blocked[3] = [b for b in edits.blocked if b.weekday == 3]
    edits.blocked = [b for b in edits.blocked if b.weekday != 3]
    schedule.fixed = [f for f in schedule.fixed if not (f.day == 3 and f.kind is FixedKind.BLOCKED)]
    for i, p in enumerate(schedule.placements):
        if p.session.id == "swim-3":
            schedule.placements[i] = replace(p, window="Evening", start=time(19), mark="Moved", mark_from="was 6:00")
        elif p.session.id == "bike-3":
            schedule.placements[i] = replace(
                p, start=time(20, 10), minutes=50, shortened=True, mark="Shorter", mark_from="was 60 min at 19:15"
            )
    schedule.tradeoffs = [
        "Thursday's cadence ride is 50 minutes instead of 60: after the threshold swim, the 19:00–21:00 evening has "
        "room for 50.",
        "The threshold swim is on Thursday evening, 11 hours before Friday's hill repeats: no other window this week "
        "has the pool open and room for it.",
        "Sweet-spot intervals are the day after the hockey game: no other evening is free.",
        "Long ride on the trainer: rides stay indoors until April.",
    ]


def after_dark(schedule: Schedule, edits: WeekEdits) -> None:
    """Week 13 with Thursday evening free of the busy time and the cadence ride: an easy run outdoors at 18:30, after
    sunset, the only session in the window."""
    edits.blocked = [b for b in edits.blocked if b.weekday != 3]
    schedule.fixed = [f for f in schedule.fixed if not (f.day == 3 and f.kind is FixedKind.BLOCKED)]
    run = _p(_s("run-5", RUN, "Easy run", 45), 3, ("Evening", "18:30"), False)
    schedule.placements = [run if p.session.id == "bike-3" else p for p in schedule.placements]


def away_days(schedule: Schedule, edits: WeekEdits) -> None:
    """Week 13 away Wednesday to Friday, running outdoors and a treadmill there, a Hotel window 6:00–7:00: the
    threshold swim moves home to Saturday at 10:10 (the long ride to 7:00), sweet-spot intervals to Sunday at 16:30,
    Wednesday's gym strength becomes body-weight strength and Thursday's cadence ride an easy run; Friday's hill
    repeats stay, on the treadmill there."""
    days = [2, 3, 4]
    edits.away = [Away(days=days, there=[AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL])]
    for d in days:
        edits.windows[d] = [_w("Hotel", "6:00", "7:00")]
    edits.replaced_blocked[3] = [b for b in edits.blocked if b.weekday == 3]
    edits.blocked = [b for b in edits.blocked if b.weekday not in days]
    schedule.fixed = [f for f in schedule.fixed if not (f.day in days and f.kind is FixedKind.BLOCKED)]
    hotel = {"window": "Hotel", "start": time(6), "away": True}
    out = []
    for p in schedule.placements:
        sid = p.session.id
        if sid == "strength-2":
            body = replace(p.session, name=BODY_WEIGHT, minutes=40, swapped_from="gym, 60 min")
            p = replace(p, session=body, minutes=40, **hotel, mark="Swapped", mark_from="was gym, 60 min")
        elif sid == "bike-3":
            run = Session("bike-3", RUN, "Easy run", 45, swapped_from="cadence and recovery, 60 min")
            p = replace(p, session=run, day=3, minutes=45, indoor=False, **hotel, mark="Swapped")
            p = replace(p, mark_from="was cadence and recovery, 60 min")
        elif sid == "run-2":
            p = replace(p, **hotel, weather_change=None, weather_reason=None)
        elif sid == "swim-3":
            p = replace(p, day=5, start=time(10, 10), mark="Moved", mark_from="was Thu 6:00")
        elif sid == "bike-1":
            p = replace(p, start=time(7), mark="Moved", mark_from="was 8:00")
        elif sid == "bike-2":
            p = replace(p, day=6, window="Evening", start=time(16, 30), mark="Moved", mark_from="was Wed 18:00")
        out.append(p)
    schedule.placements = sorted(out, key=lambda p: (p.day, p.start))
    schedule.tradeoffs = [
        "Saturday has the long ride and the threshold swim: the pool is open 8:00–12:00 at weekends, and no other day "
        "at home has a pool window with room.",
        "Sweet-spot intervals are on Sunday evening, after the long run: the trainer is at home and no other evening "
        "is free.",
        "Bike is 4 h 15 this week instead of 5 h 15: the cadence ride became a run while you're away.",
        "Hill repeats stay on Friday, on the treadmill where you are.",
        "Long ride on the trainer: rides stay indoors until April.",
    ]


TO_WORK = Leg(Direction.TO_WORK, time(8, 30), 15)
HOME = Leg(Direction.HOME, time(17), 15)


def commute_week(schedule: Schedule, edits: WeekEdits, variant: str) -> None:
    """Week 13 with the commute (Week, Today and Session details, commute): Tuesday's easy run with strides is 15 to
    work and 25 on the treadmill at 17:30, and Thursday gets a 30-minute easy run on the commute both ways, its cadence
    ride down to 30 minutes to keep the week at 11 h. In commute-off, Tuesday's commute is skipped (the run whole at
    17:30) and freezing rain moves Thursday's to the treadmill at 7:10."""
    run4 = Session("run-4", RUN, "Easy run", 30, commute=True)
    out = []
    for p in schedule.placements:
        if p.session.id == "run-3":
            s = replace(p.session, commute=True)
            if variant == "commute-off":
                p = replace(p, session=s, window="Evening", start=time(17, 30), indoor=True)
            else:
                p = replace(
                    p, session=s, window="Evening", start=time(17, 30), minutes=25, indoor=True, legs=(TO_WORK,)
                )
        elif p.session.id == "bike-3":
            p = replace(p, minutes=30)
        out.append(p)
    if variant == "commute-off":
        out.append(
            Placement(
                run4,
                3,
                "Morning",
                time(7, 10),
                30,
                True,
                False,
                weather_change="Thursday: commute run moved to the treadmill at 7:10",
                weather_reason="Freezing rain forecast for both legs, 8:00–18:00.",
                was_day=3,
                was_window=week_types.COMMUTE,
                was_start=time(8, 30),
                was_indoor=False,
                was_legs=(TO_WORK, HOME),
            )
        )
        edits.commute_off = [1]
        schedule.tradeoffs = [
            "Sweet-spot intervals are the day after the hockey game: no other evening is free.",
            "Thursday's cadence ride is 30 minutes: the easy run is the day's third session, and the week stays at "
            "11 h.",
            "Long ride on the trainer: rides stay indoors until April, and so do bike commutes.",
        ]
    else:
        out.append(Placement(run4, 3, week_types.COMMUTE, time(8, 30), 0, False, False, legs=(TO_WORK, HOME)))
        schedule.tradeoffs = [
            "Sweet-spot intervals are the day after the hockey game: no other evening is free.",
            "Tuesday's run takes the leg to work only: a leg home would leave 10 minutes, too short on its own.",
            "Thursday's cadence ride is 30 minutes: the commute run is the day's third session, and the week stays at "
            "11 h.",
            "Long ride on the trainer: rides stay indoors until April, and so do bike commutes.",
        ]
    schedule.placements = sorted(out, key=lambda p: (p.day, p.start))


def red_wednesday(schedule: Schedule, edits: WeekEdits) -> None:
    """Today's low-readiness state: red on Wednesday made the sweet-spot intervals an easy spin."""
    i = next(i for i, p in enumerate(schedule.placements) if p.session.id == "bike-2")
    p = schedule.placements[i]
    schedule.placements[i] = replace(p, session=easy_version(p.session))
    edits.changes.append(
        Change(
            rule=Rule.READINESS,
            kind=ChangeKind.EASIER,
            reason="Readiness is red.",
            session="bike-2",
            weekday=2,
            window="Evening",
            start=time(18),
            indoor=True,
            was="sweet-spot intervals (75 min, hard)",
        )
    )


def week_15() -> tuple[Schedule, WeekEdits]:
    """Week 15, the Week mockup's overfull state."""
    tournament = [
        FixedEvent(d, time(18), 180, FixedKind.ACTIVITY, "Hockey tournament", ActivityIntensity.HARD, legs=True)
        for d in (1, 3)
    ]
    blocked = [FixedEvent(d, time(9, 45), 615, FixedKind.BLOCKED, "Away") for d in (5, 6)]
    long_ride = _s("bike-1", BIKE, "Long ride", 195, key=True, long=True)
    schedule = Schedule(
        week_start=WEEK_15,
        placements=[
            _p(_s("swim-2", SWIM, "Endurance swim", 60), 0, ("Morning", "6:00"), True),
            _p(_s("strength-1", STRENGTH, "Strength: full body", 60, legs=True), 0, ("Evening", "17:45"), True),
            _p(_s("strength-2", STRENGTH, "Strength: full body", 60, legs=True), 1, ("Morning", "6:00"), True),
            _p(_s("run-3", RUN, "Easy run with strides", 40), 1, ("Morning", "7:15"), False),
            _p(_s("swim-3", SWIM, "Threshold swim (CSS)", 60, HARD, key=True), 2, ("Morning", "6:00"), True),
            _p(_s("bike-2", BIKE, "Sweet-spot intervals", 75, HARD, key=True), 2, ("Evening", "18:00"), True),
            _p(_s("run-2", RUN, "Tempo run", 50, HARD), 3, ("Morning", "6:00"), True),
            _p(_s("bike-3", BIKE, "Cadence and recovery", 60), 4, ("Morning", "6:00"), True),
            _p(long_ride, 5, ("Morning", "7:00"), True, minutes=156),
            _p(_s("run-1", RUN, "Long run", 95, key=True, long=True), 6, ("Morning", "7:15"), False),
        ],
        fixed=[*tournament, *blocked],
        dropped=[
            _s("swim-1", SWIM, "Technique and drills", 45),
            _s("strength-3", STRENGTH, "Strength: full body", 45, legs=True),
        ],
        tradeoffs=[
            "Tempo run on Thursday is on the indoor track: wind over 40 km/h.",
            "Sweet-spot intervals sit between two tournament evenings: hard days back to back.",
        ],
        cost=0,
        optimal=True,
    )
    edits = WeekEdits(
        activities=[Occurrence(activity="hockey-tournament", weekday=d, start=time(18), minutes=180) for d in (1, 3)],
        blocked=[BlockedTime(weekday=d, start=time(9, 45), end=time(20)) for d in (5, 6)],
    )
    return schedule, edits


def _decision(p: Placement, cost: str, rules: list[str], moves: list[Option], skip: str) -> dict:
    """A decision about a placed session, as `decisions.find` words it: keep it where it is with its cost, the moves,
    or skip it this week."""
    name, start = p.session.name, format_clock(p.start)
    end = format_clock((datetime.combine(WEEK_13, p.start) + timedelta(minutes=p.minutes)).time())
    keep = Option("keep", f"{DAY_FULL[p.day]} {start}–{end}", "Where it is now.", cost, "ask", p.day, p.window, start,
                  p.indoor, rules)  # fmt: skip
    skip_it = Option("skip", "Skip it this week", "", skip, "skip")
    question = f"{name}, {DAY_FULL[p.day]} {start}"
    return Decision(p.session.id, name, p.session.sport.value, p.session.hard, p.minutes, p.day, start, p.window,
                    p.indoor, rules, question, cost, False, [keep, *moves, skip_it]).as_dict()  # fmt: skip


def _move(day: int, start: str, end: str, where: str, cost: str, level: str, rules: list[str]) -> Option:
    window = "Evening" if parse_clock(start).hour >= 12 else "Morning"
    return Option("move", f"{DAY_FULL[day]} {start}–{end}", where, cost, level, day, window, start, True, rules)


# Week 13's hard days from Tuesday's game to Friday's hill repeats, as the explainer words them.
HARD_RUN = "Hard days back to back: Tuesday to Friday, 4 hard days in a row"
HARD_LONG = "A hard and a long session the same day"


def your_call(schedule: Schedule, edits: WeekEdits, variant: str) -> None:
    """Week 13 with Your call: Tuesday's game, then a hard session each day to Friday. Each of the three asks (the
    latest of a pair is asked about, `decisions._owner`); the intervals also come the day after the game. With
    ``decided``, the athlete accepted all as planned (`service.accept_all`): each kept where it is."""
    by_id = {p.session.id: p for p in schedule.placements}
    schedule.decisions = [
        _decision(
            by_id["bike-2"],
            f"{HARD_RUN}; a key session the day after a hard activity: Hockey game on Tuesday",
            ["hard_activity", "hard_back_to_back"],
            [_move(5, "16:00", "17:15", "Indoors.", HARD_LONG, "ask", ["hard_with_long"]),
             _move(6, "16:00", "17:15", "Indoors.", HARD_LONG, "ask", ["hard_with_long"])],
            "The week loses 75 min of riding.",
        ),
        _decision(
            by_id["swim-3"],
            HARD_RUN,
            ["hard_back_to_back"],
            [_move(5, "16:00", "17:00", "At the pool.", "Small: moved from where the last plan had it", "small", [])],
            "The week loses 60 min of swimming.",
        ),
        _decision(
            by_id["run-2"],
            HARD_RUN,
            ["hard_back_to_back"],
            [_move(6, "16:00", "16:50", "On the treadmill.", HARD_LONG, "ask", ["hard_with_long"])],
            "The week loses 50 min of running.",
        ),
    ]  # fmt: skip
    # The costs the athlete decides aren't Trade-offs the planner made.
    schedule.tradeoffs = [t for t in schedule.tradeoffs if "hockey game" not in t]
    if variant == "decided":
        for raw in schedule.decisions:
            service._answer(edits, schedule, from_dict(raw), "keep")
        schedule.decisions = []


def no_place_decisions() -> list[dict]:
    """Week 15's two sessions with no place, each asked about (`decisions.find`): nothing kept is in their way, so
    the answer is skip, or a change to the week's activities or windows."""
    out = []
    for sid, name, minutes, sport, why, skip in (
        ("swim-1", "Technique and drills", 45, SWIM, "no window left with the pool open", "swimming"),
        ("strength-3", "Strength: full body", 45, STRENGTH, "leg strength only fits the day before the long run",
         "strength"),
    ):  # fmt: skip
        skip_it = Option("skip", "Skip it this week", "", f"The week loses {minutes} min of {skip}.", "skip")
        out.append(Decision(sid, name, sport.value, False, minutes, None, None, None, False, [],
                            f"No place for {name} this week", f"No place fits it: {why}.", True,
                            [skip_it]).as_dict())  # fmt: skip
    return out


def week_16() -> Schedule:
    """Week 16 as far as Today's rest-day state shows it: Monday free, Tuesday's swim and run."""
    return Schedule(
        week_start=WEEK_16,
        placements=[
            _p(_s("swim-1", SWIM, "Technique and drills", 45), 1, AM, True),
            _p(_s("run-3", RUN, "Easy run", 35), 1, PM, False),
            _p(_s("strength-1", STRENGTH, "Strength: full body", 45, legs=True), 2, AM, True),
            _p(_s("swim-3", SWIM, "Swim test: 400 m and 200 m time trials (CSS)", 45, HARD, key=True), 3, AM, True),
            _p(_s("bike-2", BIKE, "Bike test: 20-minute time trial (FTP)", 60, HARD, key=True), 3, PM, True),
            _p(_s("bike-1", BIKE, "Long ride", 150, key=True, long=True), 5, AM, True),
            _p(_s("run-2", RUN, "Run test: 30-minute time trial (threshold pace)", 50, HARD, key=True), 6, AM, False),
        ],
        fixed=[],
        dropped=[],
        tradeoffs=[],
        cost=0,
        optimal=True,
    )


WEEK_1 = date(2026, 11, 30)


def week_1() -> Schedule:
    """Week 1 as the no-sources state draws its Monday: technique swim in the morning, strength in the evening, and
    nothing on Tuesday."""
    return Schedule(
        week_start=WEEK_1,
        placements=[
            _p(_s("swim-1", SWIM, "Technique and drills", 45), 0, AM, True),
            _p(_s("strength-1", STRENGTH, "Strength: full body", 60, legs=True), 0, PM, True),
            _p(_s("bike-1", BIKE, "Endurance ride", 60), 2, PM, True),
            _p(_s("swim-2", SWIM, "Endurance swim", 45), 3, AM, True),
            _p(_s("run-1", RUN, "Easy run", 40), 3, PM, False),
            _p(_s("strength-2", STRENGTH, "Strength: full body", 45, legs=True), 4, AM, True),
            _p(_s("bike-2", BIKE, "Long ride", 90, long=True), 5, AM, True),
            _p(_s("run-2", RUN, "Long run", 55, long=True), 6, AM, False),
        ],
        fixed=[],
        dropped=[],
        tradeoffs=[],
        cost=0,
        optimal=True,
    )


# The key-expiring state: the next season, 30 weeks from Monday, November 1, 2027 to a race on May 28, 2028.
KEY_SEASON = {"plan_start": date(2027, 11, 1), "race_date": date(2028, 5, 28), "body_weight_kg": None}
KEY_WEEK_3 = date(2027, 11, 15)


def key_week_3() -> Schedule:
    """Week 3 of the next season as far as the key-expiring state shows it: Tuesday's easy run, nothing Wednesday."""
    return Schedule(
        week_start=KEY_WEEK_3,
        placements=[
            _p(_s("run-1", RUN, "Easy run", 40), 1, PM, False),
            _p(_s("swim-1", SWIM, "Technique and drills", 45), 3, AM, True),
            _p(_s("bike-1", BIKE, "Endurance ride", 75), 5, AM, True),
            _p(_s("run-2", RUN, "Long run", 60, long=True), 6, AM, False),
        ],
        fixed=[],
        dropped=[],
        tradeoffs=[],
        cost=0,
        optimal=True,
    )


# Solving the other weeks the same way every run


class _OneWorker(cp_model.CpSolver):
    seed = 0

    def solve(self, model, *args, **kwargs):
        self.parameters.num_workers = 1
        self.parameters.random_seed = self.seed
        self.parameters.max_time_in_seconds = 120
        return super().solve(model, *args, **kwargs)


@contextmanager
def _one_worker(seed: int = 0):
    """The scheduler solves with `_OneWorker` inside: one worker and a fixed seed, so a week with equally good
    placements gets the same one every run, whatever the machine's load. The seed picks which of them."""
    original = solver.cp_model.CpSolver
    solver.cp_model.CpSolver = type("_Seeded", (_OneWorker,), {"seed": seed})
    try:
        yield
    finally:
        solver.cp_model.CpSolver = original


_SOLVED: dict[tuple, list[Schedule]] = {}

# Weeks 1 to 12 as the scheduler placed them when the Health and Season mockups were matched: their activities give
# the metric chart's daily load and hard days, so a scheduler change mustn't move them. One string per week:
# "session:day:window+start", window M (Morning) or E (Evening). A week whose solved sessions differ (another
# scenario's settings) keeps the solver's placements.
PAST_WEEKS = (
    (
        "bike-1:0:M0545 strength-1:0:E1730 swim-3:1:M0600 swim-1:2:M0600 bike-3:2:M0640 bike-2:3:M0545 "
        "strength-2:3:M0655 run-3:4:M0545 run-2:5:M0700 swim-2:5:M0800 strength-3:6:M0700 run-1:6:E1600"
    ),
    (
        "bike-3:0:M0545 strength-1:1:M0545 swim-3:1:M0655 swim-2:2:M0600 run-3:2:E1730 strength-3:3:M0545 "
        "bike-1:3:E1730 bike-2:4:M0545 strength-2:5:M0700 run-1:5:M0810 swim-1:6:M0800 run-2:6:E1600"
    ),
    (
        "strength-1:0:M0545 bike-1:0:E1730 run-2:1:M0545 swim-1:2:M0600 run-3:2:M0645 strength-2:3:M0545 "
        "bike-2:3:M0655 swim-2:4:M0600 strength-3:5:E1600 run-1:5:E1710 swim-3:6:M0800 bike-3:6:M0900"
    ),
    (
        "swim-2:0:M0600 bike-2:0:E1730 strength-1:1:M0545 swim-1:2:M0600 run-2:2:E1730 swim-3:3:M0600 "
        "run-3:4:M0545 run-1:5:E1600 bike-3:5:E1710 bike-1:6:E1600 strength-2:6:E1750"
    ),
    (
        "bike-3:0:M0545 swim-2:0:M0705 swim-3:1:M0600 strength-1:1:M0705 run-3:2:M0545 bike-1:3:M0545 "
        "strength-3:3:E1730 bike-2:4:M0545 run-1:5:M0700 strength-2:5:M0815 run-2:6:M0700 swim-1:6:M0800"
    ),
    (
        "swim-2:0:M0600 run-3:0:M0705 swim-3:1:M0600 strength-1:1:E1730 swim-1:2:M0600 run-4:2:M0650 "
        "bike-1:3:M0545 strength-2:3:E1730 bike-2:4:M0545 run-1:5:M0700 strength-3:5:E1600 run-2:6:M0700 "
        "bike-3:6:E1600"
    ),
    (
        "swim-1:0:M0600 strength-1:0:M0655 bike-1:0:E1730 run-2:1:E1730 swim-2:2:M0600 run-4:2:E1730 "
        "strength-2:3:M0545 bike-2:3:E1730 run-3:4:M0545 run-1:5:M0700 strength-3:5:M0825 swim-3:6:M0800 "
        "bike-3:6:M0910"
    ),
    (
        "strength-1:0:E1730 bike-1:0:E1840 swim-3:1:M0600 swim-2:2:M0600 bike-2:3:E1730 swim-1:4:M0600 "
        "run-1:5:E1600 strength-2:5:E1710 run-2:6:M0700 bike-3:6:E1600"
    ),
    (
        "swim-2:0:M0600 run-3:0:M0705 swim-3:1:M0600 strength-1:1:E1730 swim-1:2:M0600 run-4:2:M0650 "
        "bike-1:3:M0545 strength-2:3:E1730 bike-2:4:M0545 run-1:5:M0700 strength-3:5:E1600 run-2:6:M0700 "
        "bike-3:6:E1600"
    ),
    (
        "swim-1:0:M0600 strength-1:0:M0655 bike-1:0:E1730 run-2:1:E1730 swim-2:2:M0600 run-4:2:E1730 "
        "strength-2:3:M0545 bike-2:3:E1730 run-3:4:M0545 run-1:5:M0700 strength-3:5:M0825 swim-3:6:M0800 "
        "bike-3:6:M0910"
    ),
    (
        "bike-3:0:M0545 swim-2:0:M0720 strength-1:1:M0545 run-2:1:E1730 swim-1:2:M0600 run-4:2:M0655 "
        "run-1:3:M0545 strength-2:3:E1730 swim-3:4:M0600 strength-3:5:M0700 bike-1:5:E1600 bike-2:6:E1600 "
        "run-3:6:E1735"
    ),
    (
        "run-1:0:E1730 strength-1:0:E1840 swim-3:1:M0600 swim-2:2:M0600 run-3:2:M0650 bike-2:3:E1730 "
        "swim-1:4:M0600 run-2:5:M0700 bike-3:5:E1600 strength-2:6:M0700 bike-1:6:M0810"
    ),
)
WINDOW_NAMES = {"M": "Morning", "E": "Evening"}


# Where the example weeks' sessions were when the Week mockups were drawn, as `PAST_WEEKS`: week 13, week 14 after it,
# and week 15 of the overfull scenario. The solver starts from there, as a re-plan does, so of a week's equally good
# solves it finds the drawn one whatever changed in the scheduler; a week the rules now place better still moves.
EXAMPLE_WEEKS = {
    WEEK_13: (
        "swim-1:0:M0600 bike-3:0:E1730 run-1:1:M0545 strength-1:1:E1730 swim-2:2:M0600 run-3:2:M0715 run-2:3:M0715 "
        "strength-3:3:E1915 swim-3:4:M0600 bike-1:5:M0745 run-4:5:M0700 bike-2:6:M0700 strength-2:6:M0830"
    ),
    WEEK_14: (
        "run-3:0:M0700 bike-3:0:E1730 bike-1:1:M0545 strength-1:1:E1730 swim-2:2:M0600 run-4:2:M0715 run-2:3:M0700 "
        "strength-3:3:E1730 swim-3:4:M0600 run-1:5:M0700 strength-2:5:M0830 swim-1:6:M0800 bike-2:6:E1600"
    ),
    WEEK_15: (
        "run-1:0:M0545 swim-3:0:M0715 strength-1:0:E1730 swim-1:1:M0600 bike-2:1:M0700 run-3:2:M0645 "
        "strength-2:2:M0730 bike-1:2:E1730 swim-2:3:M0600 run-2:3:M0715 strength-3:4:M0545"
    ),
}

# Scenarios whose week 13 is drawn with other start times than `EXAMPLE_WEEKS`: their sessions' places, by scenario.
EXAMPLE_STARTS = {
    "example-link": "bike-1:5:M0700 run-4:5:M1000",
    "example-linked": "bike-1:5:M0700 run-4:5:M1000",
    "example-away-week": "bike-1:5:M0700 run-4:5:M1000",
}


# The solver's seed for the change some scenarios make to their week, picked like `EXAMPLE_SEED`: of the equally good
# weeks, the one drawn. The others use `EXAMPLE_SEED`.
CHANGE_SEEDS = {"draft-phone": 13, "example-not-kept": 0, "example-away-week": 2}


def _drawn_places(week: str) -> dict[str, tuple[int, str, time]]:
    """The day, window and start of each session in a week written as `PAST_WEEKS` writes them."""
    where = {}
    for item in week.split():
        sid, day, at = item.split(":")
        where[sid] = (int(day), WINDOW_NAMES[at[0]], time(int(at[1:3]), int(at[3:])))
    return where


def _as_drawn(schedule: Schedule, week: int) -> Schedule:
    """``schedule`` (week ``week``, 0-based, solved) with its sessions where ``PAST_WEEKS`` puts them."""
    if week >= len(PAST_WEEKS):
        return schedule
    where = _drawn_places(PAST_WEEKS[week])
    if set(where) != {p.session.id for p in schedule.placements} or any(p.legs for p in schedule.placements):
        return schedule
    placements = [
        replace(p, day=where[p.session.id][0], window=where[p.session.id][1], start=where[p.session.id][2])
        for p in schedule.placements
    ]
    return replace(schedule, placements=placements)


def _solve_season(
    store: Store, drawn: dict[date, Schedule], seeds: dict[date, int] | None = None, variant: str = ""
) -> None:
    """Every week of the plan, oldest first: the drawn ones as drawn, the others solved as of their Monday, with the
    solver's seed ``seeds`` gives a week (0 by default). ``variant``: the scenario, for `EXAMPLE_STARTS`.

    Scenarios with the same settings share one solve, so seeding them all stays quick.
    """
    seeds = seeds or {}

    def drawn_places(monday: date) -> dict[str, tuple[int, str, time]]:
        if not seeds or monday not in EXAMPLE_WEEKS:
            return {}
        own = _drawn_places(EXAMPLE_STARTS.get(variant, "")) if monday == WEEK_13 else {}
        return {**_drawn_places(EXAMPLE_WEEKS[monday]), **own}

    def solve(week: Week) -> Schedule:
        edits_ = store.edits(week.start)
        at = drawn_places(week.start)
        places = {sid: place[:2] for sid, place in at.items()}
        schedule = plan_week(s, week, edits_, previous_week=previous, previous=places)
        if not at:
            return schedule
        # Planned again from its drawn start times: they stay wherever that costs the same.
        last = replace(
            schedule,
            placements=[
                replace(p, start=at[p.session.id][2]) if (p.day, p.window) == at.get(p.session.id, ())[:2] else p
                for p in schedule.placements
            ],
        )
        return plan_week(s, week, edits_, previous_week=previous, last_solve=last)

    edits = {monday: store.edits(monday).model_dump_json() for monday in seeds}
    key = (
        store.settings().model_dump_json(),
        tuple(sorted(drawn)),
        tuple(sorted(seeds.items())),
        str(edits),
        EXAMPLE_STARTS.get(variant),
    )
    if key in _SOLVED:
        for schedule in _SOLVED[key]:
            store.save_schedule(schedule)
        return
    solved = _SOLVED[key] = []
    with _one_worker():
        s = store.settings()
        previous = None
        for week in season(s):
            if week.start in drawn:
                schedule = drawn[week.start]
            elif week.start in seeds:
                with _one_worker(seeds[week.start]):
                    schedule = solve(week)
            else:
                schedule = solve(week)
                if week.start < WEEK_13:
                    schedule = _as_drawn(schedule, week.index)
            store.save_schedule(schedule)
            solved.append(deepcopy(schedule))  # as solved: the scenario may change its own week after this
            previous = schedule


# Synced data: activities, health and nutrition


def _local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), TZ)


SPORT_TYPE = {SWIM: "lap_swimming", BIKE: "indoor_cycling", RUN: "running", STRENGTH: "strength_training"}


# The Season mockup's load chart and weekly hours, read from the render: training stress per day from the plan's
# first day to the day before week 13, the hours of swim, bike and run done in each of weeks 1 to 12, and the
# weeks before the plan, whose easy rides carry fitness 38 and fatigue 39 into its first day (January 9 carries a
# little less than the chart draws). Week 12 is the planner's recovery and test week.
DESIGN_TSS = (
    50, 55, 58, 51, 29, 76, 58, 44, 66, 71, 62, 35, 92, 71, 42, 64, 68, 59, 34, 89, 68, 36, 54, 57, 50, 29,
    75, 57, 50, 76, 81, 71, 41, 106, 81, 56, 84, 90, 78, 45, 112, 90, 38, 57, 61, 53, 30, 80, 61, 51, 77, 82,
    71, 41, 107, 82, 58, 87, 92, 81, 46, 122, 92, 58, 88, 93, 82, 47, 122, 93, 43, 63, 68, 59, 34, 89, 68,
    43, 65, 70, 60, 35, 91, 70,
)  # fmt: skip
DESIGN_DONE_HOURS = (6.6, 8.0, 7.7, 6.5, 9.2, 10.2, 6.9, 9.3, 10.5, 10.6, 7.7, 7.9)
PRE_PLAN = ((105, 41.3), (7, 35.8))  # (days, daily stress), oldest first
# Training calories: with the resting estimate, the 3,030 kcal a day the Nutrition mockup burns.
KCAL_PER_MINUTE = 7.11
STRENGTH_TSS_PER_HOUR = 64  # load.effort_tss at a moderate effort, what strength scores without data


def _scored(a: Activity, tss: float) -> Activity:
    """``a`` with the power (bike) or distance (swim, run) that scores ``tss`` against the design's thresholds."""
    s = settings()
    hours = a.duration_s / 3600
    if a.sport == BIKE.value:
        return replace(a, avg_power=round(s.ftp_w * (tss / hours / 100) ** 0.5, 1))
    if a.sport == RUN.value:
        speed = 1000 / s.run_threshold_s_per_km * (tss / hours / 100) ** 0.5
    else:
        speed = 100 / s.swim_css_s_per_100m * (tss / hours / 100) ** (1 / 3)
    return replace(a, distance_m=round(speed * a.duration_s))


def _history_activities(
    store: Store, now: datetime, example: bool = False, done_by: datetime | None = None
) -> list[Activity]:
    """Easy rides before the plan, weeks 1 to 11 done as the Season mockup draws them (93 h, its fitness, fatigue
    and form), and the drawn week 13 as its mockups say (the example week as `_example_done` says)."""
    today = now.date()
    plan_start = settings().plan_start
    out = []
    day = plan_start - timedelta(days=sum(n for n, _ in PRE_PLAN))
    for n, tss in PRE_PLAN:
        for _ in range(n):
            out.append(_scored(_activity(BIKE, f"pre-{day.isoformat()}", "Easy ride", day, time(6, 30), 60), tss))
            day += timedelta(days=1)
    for monday, schedule in sorted(store.schedules().items()):
        if monday >= WEEK_13 or monday >= today:
            continue
        week = (monday - plan_start).days // 7
        tri = [p for p in schedule.placements if p.session.sport is not STRENGTH]
        scale = DESIGN_DONE_HOURS[week] * 60 / sum(p.minutes for p in tri)
        for d in range(7):
            day = monday + timedelta(days=d)
            target = DESIGN_TSS[(day - plan_start).days]
            todays = [p for p in schedule.placements if p.day == d]
            strength = [p for p in todays if p.session.sport is STRENGTH]
            sessions = [p for p in todays if p.session.sport is not STRENGTH]
            done = []
            for p in sessions:
                minutes = round(p.minutes * scale)
                sid = f"{monday.isoformat()}-{p.session.id}"
                done.append(_activity(p.session.sport, sid, p.session.name, day, p.start, minutes))
            # Strength scores by its length alone: no longer than leaves the rest of the day's stress to the others.
            left = target
            for p in strength:
                minutes = p.minutes if sessions else round(target / len(strength) / STRENGTH_TSS_PER_HOUR * 60)
                minutes = min(minutes, round(left * 0.6 / STRENGTH_TSS_PER_HOUR * 60)) if sessions else minutes
                left -= minutes / 60 * STRENGTH_TSS_PER_HOUR
                out.append(
                    _activity(STRENGTH, f"{monday.isoformat()}-{p.session.id}", "Strength", day, p.start, minutes)
                )
            total = sum(a.duration_s for a in done)
            out += [_scored(a, left * a.duration_s / total) for a in done]
    out = [replace(a, calories=round(a.duration_s / 60 * KCAL_PER_MINUTE)) for a in out]
    if example:
        out += _example_done(store.schedule(WEEK_13), done_by or now)
    elif today > WEEK_13:
        out.append(_activity(STRENGTH, "w13-strength-1", "Strength", WEEK_13, time(17, 45), 35))
        swim = _activity(SWIM, "w13-swim-2", "Pool swim", WEEK_13 + timedelta(days=1), time(6, 0), 58)
        out.append(replace(swim, distance_m=2750, avg_hr=138))
    # Scenarios after the design date (low-readiness, long-day, rest-day): those days done as planned.
    for monday, schedule in sorted(store.schedules().items()):
        for p in schedule.placements:
            day = monday + timedelta(days=p.day)
            if not WEEK_13 + timedelta(days=1) <= day < today or p.session.sport not in SPORT_TYPE:
                continue
            if day == WEEK_13 + timedelta(days=1) and p.session.id == "swim-2" or example and monday == WEEK_13:
                continue  # done above
            out.append(
                _activity(
                    p.session.sport, f"{monday.isoformat()}-{p.session.id}", p.session.name, day, p.start, p.minutes
                )
            )
    return out


def _example_done(schedule: Schedule, now: datetime) -> list[Activity]:
    """The example week as the watch recorded it up to ``now``: Monday's first session missed, its second partly
    done (35 minutes), and every later session that ended by ``now`` done as planned."""
    out = []
    monday = [p for p in sorted(schedule.placements, key=lambda p: (p.day, p.start)) if p.day == 0]
    for p in sorted(schedule.placements, key=lambda p: (p.day, p.start)):
        day = WEEK_13 + timedelta(days=p.day)
        ended = _local(day, p.start.hour, p.start.minute) + timedelta(minutes=p.minutes)
        if ended > now or p.session.sport not in SPORT_TYPE or p is monday[0]:
            continue
        minutes = 35 if len(monday) > 1 and p is monday[1] else p.minutes
        sid = f"w13-{p.session.id}"
        out.append(_activity(p.session.sport, sid, p.session.name, day, p.start, minutes))
    return out


def _swim_laps() -> dict:
    """Tuesday's swim as the watch recorded it, following the workout: a lap per step and rest, the cool-down
    stopped at 150 m (session `done`: ticks, then "150 m"). 2,750 m in all."""
    laps = [(480, 400)]
    laps += [(68, 50), (15, 0)] * 4
    laps += [(605, 500), (30, 0), (614, 500), (30, 0), (612, 500), (30, 0), (610, 500), (30, 0)]
    laps.append((200, 150))
    return {"distance_m": 2750.0, "laps": [list(lap) for lap in laps]}


# The one map picture of the invented map service, repeated: no street of it is anywhere.
STREET_TILE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><path fill="#f2efe9" d="M0 0h256v256H0z"/>'
    '<path fill="#c8e2b8" d="M20 28h72v56H20z"/>'
    '<path fill="#aad3df" d="M168 0q-24 64 8 128t-8 128h26q30-64-2-128t2-128z"/>'
    '<path fill="none" stroke="#d3cbc0" stroke-width="8" d="M0 104h256M116 0v256M0 200h256M48 104v152"/>'
    '<path fill="none" stroke="#fff" stroke-width="6" d="M0 104h256M116 0v256M0 200h256M48 104v152"/>'
    '<path fill="none" stroke="#f7c873" stroke-width="7" d="M0 152h256"/></svg>'
)


def _lap_at(share: float, metres: float) -> tuple[float, float]:
    """Where an invented loop of ``metres`` is ``share`` of the way round, in open sea: latitude and longitude."""

    def offset(t: float) -> tuple[float, float]:
        angle = 2 * math.pi * t
        r = 1 + 0.22 * math.sin(3 * angle) + 0.12 * math.cos(5 * angle) + 0.04 * math.sin(11 * angle)
        return 1.7 * r * math.cos(angle), r * math.sin(angle)

    size = metres / 11.6 / 111_320  # the loop is about 11.6 times its size around
    east, north = offset(share)
    return 30 + size * north, -40 + size * east / math.cos(math.radians(30))


def _recorded(store: Store) -> None:
    """The recordings of the `workout` scenario, second by second: invented, and the same on every run."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from fitfile import fit_file

    swim = store.activity(garmin.SOURCE, "w13-swim-2")
    laps, samples, at, metres = [], [], 0, 0.0
    heart = 96.0
    for n, (seconds, distance) in enumerate(_swim_laps()["laps"]):
        aim = 104 if not distance else 128 if distance < 500 else 136 + n / 3
        beats = []
        for k in range(seconds):
            heart += (aim - heart) / 25
            beats.append(heart)
            samples.append(
                {
                    "timestamp": swim.start + timedelta(seconds=at + k),
                    "heart_rate": round(heart + 1.5 * math.sin(k / 11)),
                    "distance": metres + distance * k / seconds,
                }
            )
        at, metres = at + seconds, metres + distance
        laps.append(
            {
                "total_timer_time": seconds,
                "total_distance": distance,
                "avg_heart_rate": round(sum(beats) / len(beats)),
                "intensity": 0 if distance else 1,
            }
        )
    store.save_activity(replace(swim, distance_m=2750.0, max_hr=146), fit_file(samples, laps=laps))

    ride = _activity(BIKE, "w13-hills", "Springfield Hills", WEEK_13, time(17, 40), 75)
    samples, metres, heart = [], 0.0, 98.0
    for k in range(75 * 60):
        hill = math.sin(k / 420 - 1.2)
        watts = 172 + 46 * hill + 22 * math.sin(k / 37) + 14 * math.sin(k / 7.3)
        speed = 8.1 - 2.6 * hill + 0.4 * math.sin(k / 53)
        heart += (92 + watts * 0.27 + k / 700 - heart) / 40
        samples.append(
            {
                "timestamp": ride.start + timedelta(seconds=k),
                "heart_rate": round(heart),
                "distance": metres,
                "speed": speed,
                "power": round(watts),
                "cadence": round(84 - 7 * hill + 2 * math.sin(k / 19)),
                "enhanced_altitude": 142 - 58 * math.cos(k / 420 - 1.2),
            }
        )
        metres += speed
    beats = [x["heart_rate"] for x in samples]
    watts = [x["power"] for x in samples]
    course = [x["distance"] for x in samples]
    for k, x in enumerate(samples):  # no GPS in a tunnel, for a minute and a half
        place = _lap_at(x["distance"] / metres, metres) if not 3300 <= k < 3390 else (None, None)
        x["position_lat"], x["position_long"] = place
    laps = [{"total_timer_time": 900, "total_distance": course[i + 899] - course[i]} for i in range(0, 4500, 900)]
    ride = replace(
        ride,
        type_key="road_biking",
        distance_m=metres,
        avg_hr=sum(beats) / len(beats),
        max_hr=max(beats),
        avg_power=sum(watts) / len(watts),
        max_power=max(watts),
    )
    store.save_activity(ride, fit_file(samples, laps=laps))

    # The strap found the pulse only after 9 minutes.
    run = _activity(RUN, "w12-trail", "Springfield Trails", WEEK_13 - timedelta(days=1), time(16, 0), 50)
    samples, metres, heart = [], 0.0, 100.0
    for k in range(50 * 60):
        hill = math.sin(k / 260)
        speed = 2.85 - 0.45 * hill + 0.08 * math.sin(k / 31)
        heart += (146 + 11 * hill + k / 500 - heart) / 45
        sample = {
            "timestamp": run.start + timedelta(seconds=k),
            "heart_rate": round(heart) if k >= 9 * 60 else 255,  # 255: none
            "distance": metres,
            "speed": speed,
            "cadence": round(84 + math.sin(k / 23)),
            "enhanced_altitude": 160 - 26 * math.cos(k / 260),
        }
        samples.append(sample)
        metres += speed
    beats = [x["heart_rate"] for x in samples[9 * 60 :]]
    run = replace(run, distance_m=metres, avg_hr=sum(beats) / len(beats), max_hr=max(beats))
    store.save_activity(run, fit_file(samples))


def _reviewed_week(store: Store) -> None:
    """How week 13's key sessions went, invented: the sweet-spot intervals ridden too hard, the threshold swim on pace
    and the long ride cut short, with an easy ride on Friday evening that wasn't planned."""
    from tri_planner.planning.workouts import Part, for_session

    s = store.settings()
    placed = {p.session.id: p for p in store.schedule(WEEK_13).placements}
    done = {
        p.session.id: next(
            a
            for a in store.activities_done(day, day, TZ)
            if a.sport == p.session.sport.value and a.name == p.session.name
        )
        for p in placed.values()
        if p.session.key and (day := WEEK_13 + timedelta(days=p.day))
    }
    store.save_activity(replace(done["bike-1"], duration_s=110 * 60.0))
    spin = _activity(BIKE, "w13-friday", "Easy ride", WEEK_13 + timedelta(days=4), time(17, 30), 45)
    store.save_activity(spin)
    for sid in ("bike-2", "swim-3"):
        laps, n, carry = [], 0, 0
        for step in for_session(placed[sid].session, placed[sid].minutes, s.swim_css_s_per_100m, s.pool).steps:
            main = step.part is Part.MAIN
            for _ in range(step.repeats):
                metres = step.distance_m or 0
                seconds = metres * (s.swim_css_s_per_100m if main else 130) / 100 if metres else step.seconds - carry
                watts = None
                if step.sport is BIKE:
                    watts = s.ftp_w * sum(step.target.ftp) / 2 if main else 120
                    n += main
                    watts += 45 if main and n > 1 else 0
                laps.append([seconds, metres, False, None, watts])
                if step.repeats > 1 and step.rest_seconds:
                    laps.append([step.rest_seconds, 0, True, None, 110 if step.sport is BIKE else None])
            # The rest after the last repeat comes off the cool-down, as the watch sends it.
            carry = step.rest_seconds if step.repeats > 1 and not step.distance_m else 0
        store.save_activity_laps(garmin.SOURCE, done[sid].source_id, laps)


def _aerobic(store: Store, few: bool) -> None:
    """What the season's runs and rides read as, invented: easy ones a little better each week, a run in the hills now
    and then, intervals and tests uneven. ``few``: runs with a heart rate only lately, and rides without power."""
    from tri_planner.training import aerobic

    first = settings().plan_start
    for week in range(12):
        for weekday in (2, 4):  # two easy runs on their own at noon
            day = first + timedelta(weeks=week, days=weekday)
            store.save_activity(_activity(RUN, f"noon-{day.isoformat()}", "Easy run", day, time(12, 10), 45))
    for n, a in enumerate(a for a in store.activities() if a.sport in aerobic.SPORTS):
        day = a.local_start(TZ).date()
        if day < first or few and a.sport == "run" and day < date(2027, 2, 12):
            continue
        weeks, noise = (day - first).days / 7, math.sin(n * 2.4)
        steady = any(word in a.name.lower() for word in ("easy", "long", "endurance"))
        if a.sport == "run":
            hr, better = 138 + 2 * noise, 1.18 * (1 + 0.006 * weeks) * (1 + 0.012 * math.sin(n * 1.7))
            hills = 18.0 if n % 7 == 3 else 5.0
            per_beat = better * (0.94 if hills > 10 else 1)
            output = per_beat * hr / 60
        else:
            hr, hills = 131 + 2 * noise, None
            per_beat = 1.16 * (1 + 0.005 * weeks) * (1 + 0.012 * math.sin(n * 1.7))
            output = per_beat * hr
        if few and a.sport == "bike":
            output = per_beat = None
        reading = aerobic.Reading(
            seconds=max(round(a.duration_s) - 900, 0),
            output=output,
            hr=hr,
            per_beat=per_beat,
            variation=0.05 if steady else 0.3,
            drift=0.045 - 0.0015 * weeks + 0.008 * noise if steady and per_beat and a.duration_s >= 3600 else None,
            hr_known=1.0,
            hr_jump=4.0,
            hills=hills,
        )
        store.save_aerobic_reading(a.source, a.source_id, aerobic.VERSION, vars(reading))


# The key sessions of the weeks before the plan (`_key_sessions`), by weekday.
KEY_BEFORE = (
    (1, SWIM, "Threshold intervals (CSS)", 60),
    (3, RUN, "Tempo or hills", 50),
    (5, BIKE, "Sweet-spot intervals", 75),
)


def _key_sessions(store: Store, few: bool) -> None:
    """How a year of key sessions went, invented: most on target, fewer after a short night, and as many after a day
    low in carbohydrate as after others. ``few``: only the plan's own weeks."""
    from tri_planner.training.matching import actuals_for

    s = store.settings().model_copy(update={"thresholds_updated": date(2026, 1, 5), "threshold_history": []})
    store.save_settings(s)
    if not few:
        for week in range(38):
            monday = WEEK_1 - timedelta(weeks=38 - week)
            placements = []
            for weekday, sport, name, minutes in KEY_BEFORE:
                session = _s(sport.value, sport, name, minutes, Intensity.HARD, key=True)
                placements.append(_p(session, weekday, AM, True))
                day = monday + timedelta(days=weekday)
                store.save_activity(_activity(sport, f"{monday}-{sport.value}", name, day, time(7), minutes))
            store.save_schedule(Schedule(monday, placements, [], [], [], 0, True))
    first = WEEK_1 - timedelta(weeks=38)
    known = {h.day for h in store.health()}
    rng = random.Random(4)
    # Short nights, nights of low HRV, and days low in carbohydrate.
    short, low_hrv, light = (
        {first + timedelta(days=n) for n in range(420) if rng.random() < share} for share in (0.2, 0.05, 0.4)
    )
    eaten = []
    for n in range((WEEK_13 - first).days):
        day = first + timedelta(days=n)
        if day in known:
            continue
        hrv, slept = 63 + 3 * math.sin(n * 2.1), 445 + 12 * math.sin(n * 1.3)
        store.save_health(
            HealthDay(
                garmin.SOURCE,
                day,
                hrv_ms=round(hrv - (12 if day in low_hrv else 0)),
                sleep_seconds=round(slept - (95 if day in short else 0)) * 60,
                resting_hr=50,
                body_battery_high=80,
            )
        )
        eaten.append(NutritionDay(macrofactor.SOURCE, day, carbohydrate_g=180 if day in light else 420))
    readiness.refresh(store, first, WEEK_13 + timedelta(days=1))
    if not few:
        health_import.save_days(store, eaten, {d.day: {"carbohydrate_g"} for d in eaten})
    counts = {True: 0, False: 0}
    for monday, schedule in sorted(store.schedules().items()):
        if monday >= WEEK_13:
            break
        actuals = actuals_for(store, schedule, WEEK_13)
        for p in schedule.placements:
            done = actuals.session(p).activities
            if not (p.session.key and p.session.hard and not p.session.test and len(done) == 1):
                continue
            after_short = monday + timedelta(days=p.day) in short
            counts[after_short] += 1
            missed = counts[after_short] % 3 > 0 if after_short else counts[after_short] % 6 == 0
            store.save_activity_laps(garmin.SOURCE, done[0].source_id, _followed(p, s, missed))


def _followed(p: Placement, s: Settings, missed: bool) -> list[list]:
    """The laps of a session that followed its workout, its main set on target or, ``missed``, slower than asked."""
    from tri_planner.planning.plan import race_pace
    from tri_planner.planning.workouts import for_session
    from tri_planner.training import intervals

    steps = for_session(p.session, p.minutes, s.swim_css_s_per_100m, s.pool).steps
    edges = intervals.work_steps(steps, s, race_pace(s, WEEK_13))
    laps, carry = [], 0
    for i, step in enumerate(steps):
        low, high = edges.get(i, (None, None))
        value = None
        if low or high:
            value = (low + high) / 2 if low and high else low or high
            if missed:
                value = (low or high) * (0.9 if step.sport is BIKE else 1.1)
        for _ in range(step.repeats):
            seconds = step.seconds - (carry if step.repeats == 1 else 0)
            metres = step.distance_m or 0
            if step.sport is SWIM and metres:
                seconds = metres * (value or 130) / 100
            elif step.sport is RUN:
                metres = seconds / (value or 380) * 1000
            laps.append([seconds, metres, False, None, (value or 120) if step.sport is BIKE else None])
            if step.repeats > 1 and step.rest_seconds:
                laps.append([step.rest_seconds, 0, True, None, 110 if step.sport is BIKE else None])
        carry = step.rest_seconds if step.repeats > 1 and not step.distance_m else 0
    return laps


def _intensity(store: Store, few: bool) -> None:
    """What the season's recordings hold for how easy training was, invented: each done session follows its workout's
    zones, but the easy rides from February 5 on are ridden in zone 3 for much of their time. ``few``: only the runs
    since February 12 have a recording. A session here and there has nothing to read."""
    from tri_planner.planning import workouts
    from tri_planner.planning.races import race_type
    from tri_planner.training import aerobic

    s = store.settings()
    effort = race_type(s).effort
    # A value inside each zone: watts, cm/s and seconds per 100 m.
    inside = {"bike": (110, 160, 200, 235, 270), "run": (255, 285, 320, 345, 365), "swim": (138, 124, 117, 111, 108)}
    planned = {
        f"{monday.isoformat()}-{p.session.id}": p for monday, week in store.schedules().items() for p in week.placements
    }
    for n, a in enumerate(a for a in store.activities() if a.sport in inside):
        day, p = a.local_start(TZ).date(), planned.get(a.source_id)
        reading = aerobic.Reading()
        if p is not None and n % 11 and not (few and (a.sport != "run" or day < date(2027, 2, 12))):
            values: dict[int, int] = {}
            w = workouts.for_session(p.session, p.total_minutes, s.swim_css_s_per_100m, s.pool)
            for step in w.steps:
                if step.sport.value != a.sport:
                    continue
                _, zone = workouts.zones_of(step.sport, step.target, effort)
                at = inside[a.sport][zone - 1]
                work = step.repeats * step.seconds
                drifted = 0
                if a.sport == "bike" and p.session.intensity is Intensity.EASY and day >= date(2027, 2, 5):
                    drifted = round(work * (0.72 + 0.06 * (n % 4)))
                elif zone == 2:
                    drifted = round(work * 0.05)
                values[at] = values.get(at, 0) + work - drifted
                harder = inside[a.sport][zone] if zone < 5 else at
                values[harder] = values.get(harder, 0) + drifted
                if step.rest is not None:
                    values[inside[a.sport][0]] = (
                        values.get(inside[a.sport][0], 0) + (step.repeats - 1) * step.rest_seconds
                    )
            if a.sport == "swim":
                facts = {"laps": [[seconds, round(seconds / pace * 100, 1)] for pace, seconds in values.items()]}
            else:
                low, high = min(values), max(values)
                key = "power" if a.sport == "bike" else "speed"
                bins = {"from": low, "s": [values.get(v, 0) for v in range(low, high + 1)]}
                facts = {"of": sum(values.values()), key: bins}
            reading = aerobic.Reading(hills=5.0 if a.sport == "run" else None, effort=facts)
        store.save_aerobic_reading(a.source, a.source_id, aerobic.VERSION, vars(reading))


# The threshold swims before the design date, each by its day and the seconds per 100 m past its target's slow edge.
# paces-explained: slow after February 2's short night and on February 17, with resting heart rate up.
SLOW_SWIMS = {
    "new-paces": {date(2027, 2, 4): 2, date(2027, 2, 10): 0, date(2027, 2, 13): 2, date(2027, 2, 19): 2},
    "paces-explained": {date(2027, 2, 2): 3, date(2027, 2, 10): 0, date(2027, 2, 17): 3},
}


def _threshold_swims(store: Store, swims: dict[date, int]) -> None:
    """Weeks 10 to 12 with these threshold swims in place of their hard swims and swim test, each followed on the
    watch. The thresholds then date from week 8's tests: nothing tested the CSS since."""
    from tri_planner.planning.workouts import Part, for_session

    s, tests = store.settings(), date(2027, 1, 24)
    store.save_settings(
        s.model_copy(update={"thresholds_updated": tests, "threshold_dates": {}, "threshold_history": []})
    )
    slow_edge = s.swim_css_s_per_100m + 3
    for monday in (date(2027, 2, 1), date(2027, 2, 8), date(2027, 2, 15)):
        schedule = store.schedule(monday)
        schedule.placements = [
            p for p in schedule.placements if p.session.sport is not SWIM or p.session.intensity is not Intensity.HARD
        ]
        for day, past in swims.items():
            if not monday <= day < monday + timedelta(days=7):
                continue
            session = Session(f"css-{day.day}", SWIM, "Threshold intervals (CSS)", 60, Intensity.HARD, key=True)
            schedule.placements.append(Placement(session, (day - monday).days, "Morning", time(6), 60, True, False))
            laps = []
            for step in for_session(session, 60, s.swim_css_s_per_100m, s.pool).steps:
                pace = 130 if step.part is not Part.MAIN else slow_edge + past if past else s.swim_css_s_per_100m
                for _ in range(step.repeats):
                    metres = step.distance_m or 0
                    laps.append([metres * pace / 100 if metres else step.seconds, metres])
                    if step.repeats > 1 and step.rest_seconds:
                        laps.append([step.rest_seconds, 0])
            swim = _activity(SWIM, f"css-{day.isoformat()}", "Pool swim", day, time(6), 60)
            store.save_activity(swim)
            store.save_fit_summary(swim.source, swim.source_id, {"distance_m": 2600.0, "laps": laps})
            # The week's other swims share some of these days: this one is the threshold swim's.
            store.link(swim, monday, session.id, now=_at(day, 8))
        store.save_schedule(schedule)


# The easy hard rides before the design date, each by its day and the effort the athlete gave it.
STEP_UP = ("step-up", "step-up-used")
# The sport behind its plan, with the minutes of it done over weeks 10 to 12, and over weeks 7 to 9 where those were
# short too: running goes on from the average of all six. Rested and fed as in `STEP_UP`.
BEHIND = {"behind": (SWIM, 185, None), "behind-used": (SWIM, 185, None), "behind-run": (RUN, 290, 280)}
RESTED = (*STEP_UP, *BEHIND)
EASY_RIDES = {date(2027, 2, 10): 5, date(2027, 2, 19): 6}


def _fallen_behind(activities: list[Activity], sport: Sport, first: date, minutes: int) -> list[Activity]:
    """``activities`` with ``minutes`` in all of ``sport`` over the three weeks from ``first``, as fast as they were."""
    end = first + timedelta(weeks=3)
    mine = [a for a in activities if a.sport == sport.value and first <= a.start.astimezone(TZ).date() < end]
    scale = minutes * 60 / sum(a.duration_s for a in mine)

    def shorter(a: Activity) -> Activity:
        distance = a.distance_m * scale if a.distance_m else a.distance_m
        calories = a.calories * scale if a.calories else a.calories
        return replace(a, duration_s=a.duration_s * scale, distance_m=distance, calories=calories)

    return [shorter(a) if a in mine else a for a in activities]


def _easy_rides(store: Store) -> None:
    """Weeks 11 and 12 with these sweet-spot rides in place of their hard rides and bike test, each on target and
    rated easy. The thresholds then date from week 8's tests, as in `_threshold_swims`."""
    s, tests = store.settings(), date(2027, 1, 24)
    store.save_settings(
        s.model_copy(update={"thresholds_updated": tests, "threshold_dates": {}, "threshold_history": []})
    )
    for day, effort in EASY_RIDES.items():
        monday = monday_of(day)
        schedule = store.schedule(monday)
        schedule.placements = [p for p in schedule.placements if p.session.sport is not BIKE or not p.session.hard]
        session = _s(f"sweet-{day.day}", BIKE, "Sweet-spot intervals", 75, HARD, key=True)
        placed = _p(session, day.weekday(), ("Evening", "18:00"), True)
        schedule.placements.append(placed)
        store.save_schedule(schedule)
        ride = _activity(BIKE, f"sweet-{day.isoformat()}", "Indoor cycling", day, time(18), 75)
        store.save_activity(ride)
        store.save_activity_laps(ride.source, ride.source_id, _followed(placed, s, missed=False))
        store.save_feel(ride.source, ride.source_id, Feel(effort), now=_at(day, 20))
        store.link(ride, monday, session.id, now=_at(day, 20))


def _activity(sport: Sport, sid: str, name: str, day: date, at: time, minutes: int) -> Activity:
    hour, minute = at.hour, at.minute
    return Activity(
        source=garmin.SOURCE,
        source_id=sid,
        sport=sport.value,
        type_key=SPORT_TYPE[sport],
        name=name,
        start=_local(day, hour, minute).astimezone(UTC),
        duration_s=minutes * 60.0,
        avg_hr={SWIM: 128, BIKE: 124, RUN: 136, STRENGTH: 105}[sport],
        avg_power=150 if sport is BIKE else None,
        calories=minutes * 7.0,
    )


# The Health mockup's four weeks, January 27 to February 23, read from its charts and its day-by-day list: overnight
# HRV (ms), resting heart rate (bpm), sleep (minutes), body battery's morning high and the day's low, and SpO2 (%);
# stress and steps run to February 22 ("yesterday"). Body battery on February 8 is 24, not the 36 drawn: the
# mockup marks it low, and readiness's limit is 25.
HEALTH_FIRST = date(2027, 1, 27)
DESIGN_HRV = (
    61, 67, 67, 68, 66, 60, 58, 68, 59, 67, 64, 58, 65, 62, 63, 58, 65, 68, 50, 69, 59, 64, 64, 67, 64, 53, 61, 61,
)  # fmt: skip
DESIGN_RESTING = (
    50, 50, 50, 50, 49, 51, 51, 49, 50, 50, 50, 51, 50, 51, 51, 50, 51, 50, 55, 50, 50, 54, 49, 50, 50, 50, 51, 51,
)  # fmt: skip
DESIGN_SLEEP = (
    453, 429, 467, 440, 437, 442, 354, 428, 465, 439, 469, 444, 461, 471, 446, 450, 459, 433, 426, 459, 429, 452,
    467, 445, 457, 443, 365, 365,
)  # fmt: skip
DESIGN_BATTERY = (
    76, 88, 78, 82, 75, 80, 77, 75, 86, 77, 72, 77, 24, 89, 82, 82, 74, 80, 48, 87, 72, 89, 81, 90, 77, 62, 60, 58,
)  # fmt: skip
DESIGN_BATTERY_LOW = (
    23, 31, 19, 28, 30, 32, 20, 28, 18, 30, 31, 23, 23, 28, 18, 30, 21, 25, 27, 21, 31, 19, 32, 31, 27, 31, 21, 58,
)  # fmt: skip
DESIGN_SPO2 = (
    97, 95, 95, 97, 97, 96, 97, 95, 97, 96, 96, 96, 97, 97, 96, 96, 96, 97, 96, 97, 96, 97, 97, 97, 97, 97, 96, 96,
)  # fmt: skip
DESIGN_STRESS = (
    30, 24, 34, 28, 31, 33, 24, 29, 34, 33, 34, 27, 31, 33, 26, 25, 33, 24, 33, 28, 26, 28, 27, 31, 34, 26, 31,
)  # fmt: skip
DESIGN_STEPS = (
    13110, 12630, 8210, 9930, 12850, 13170, 11170, 12920, 8750, 10090, 12310, 10750, 13140, 12540, 11330, 9610,
    11840, 9040, 8300, 12790, 12250, 11260, 10910, 12440, 12790, 11840, 9840,
)  # fmt: skip
# HRV on January 20 to 26: the 7-day baseline the metric mockup draws from January 27, and 63 on January 26.
DESIGN_HRV_BEFORE = (61, 60, 61, 67, 63, 64, 65)
# Last night's sleep stages (deep, light, REM, awake, in minutes) and score.
DESIGN_STAGES, DESIGN_SLEEP_SCORE = (58, 204, 79, 24), 64
# The athlete's range on February 23 the mockup draws, from the 60 days before it, (low, high), and the lowest and
# highest of those days, which set the scale of the overview's sparklines.
DESIGN_RANGES = {
    "hrv_ms": ((55.0, 72.0), (47, 73)),
    "resting_hr": ((47.75, 52.75), (48, 55)),
    "body_battery_high": ((72.0, 90.0), None),
    "stress_avg": ((24.0, 34.0), None),
    "spo2_avg": ((95.0, 97.0), (94, 97)),
}
# Readiness as the Health mockup reads it: its range from the 60 days before (the design's "your range"), and
# resting heart rate up from 4 bpm over its baseline, so February 14 (55) and 17 (54) count, as drawn.
READINESS = ReadinessThresholds(baseline_days=60, resting_hr_up_bpm=4)
# The "partial" variant: the watch wasn't worn January 29 to February 3 or last night, and records no stress or SpO2.
PARTIAL_GAP = (date(2027, 1, 29), date(2027, 2, 3))
HEALTH_START = date(2026, 11, 25)  # three months before the design date
# Garmin's data goes back one baseline window further, so the 3-month view has a baseline from 3 months ago.
HEALTH_DATA_START = HEALTH_START - timedelta(days=READINESS.baseline_days)


def _crafted(known: list[float], low: float, high: float, n: int, extremes: tuple[float, float] | None) -> list[float]:
    """``n`` values that, with ``known``, have the mean and standard deviation that make ``low``–``high`` the range
    (mean ± 1 sd), or as near as they can: the window's lowest and highest (``extremes``) once each, and the rest
    above and below a middle, kept between them."""
    mean, sd = (low + high) / 2, (high - low) / 2
    lo, hi = extremes or (-math.inf, math.inf)
    fixed = list(extremes or ())
    rest = n - len(fixed)

    def values(middle: float, spread: float, up: int) -> list[float]:
        return fixed + [min(max(middle + (spread if i < up else -spread), lo), hi) for i in range(rest)]

    def centred(spread: float, up: int) -> list[float]:
        a, b = mean - 50, mean + 50
        for _ in range(50):
            m = (a + b) / 2
            if statistics.fmean(known + values(m, spread, up)) < mean:
                a = m
            else:
                b = m
        return values((a + b) / 2, spread, up)

    def fitted(up: int) -> list[float]:
        a, b = 0.0, 50.0
        for _ in range(50):
            spread = (a + b) / 2
            if statistics.stdev(known + centred(spread, up)) < sd:
                a = spread
            else:
                b = spread
        return centred((a + b) / 2, up)

    # Above and below in equal numbers first, then lopsided, until the spread is reached.
    best = []
    for up in sorted(range(1, rest), key=lambda k: abs(2 * k - rest)):
        out = fitted(up)
        if abs(statistics.stdev(known + out) - sd) < 0.005:
            return out
        if not best or abs(statistics.stdev(known + out) - sd) < abs(statistics.stdev(known + best) - sd):
            best = out
    # Where the known days alone spread wider than the range (body battery), this is as close as it gets.
    return best


def _health(today: date, variant: str) -> list[HealthDay]:
    """Three months of Garmin health data: the Health mockup's four weeks, and before them nights that give the
    athlete the range the mockup draws. After the design date (the low-readiness, long-day and rest-day variants):
    nights around the same usual, the low-readiness variant's Wednesday red.
    """
    partial = variant == "partial"
    days: dict[date, dict] = {}
    for i in range(28):
        day = HEALTH_FIRST + timedelta(days=i)
        row = {
            "hrv_ms": DESIGN_HRV[i],
            "resting_hr": DESIGN_RESTING[i],
            "sleep_seconds": DESIGN_SLEEP[i] * 60,
            "sleep_score": 80 + (i % 5),
            "body_battery_high": DESIGN_BATTERY[i],
            "body_battery_low": DESIGN_BATTERY_LOW[i],
            "spo2_avg": DESIGN_SPO2[i],
        }
        if i < 27:
            row |= {"stress_avg": DESIGN_STRESS[i], "steps": DESIGN_STEPS[i]}
        days[day] = row
    last = days[HEALTH_FIRST + timedelta(days=27)]
    stages = dict(zip(("sleep_deep_seconds", "sleep_light_seconds", "sleep_rem_seconds", "sleep_awake_seconds"),
                      (m * 60 for m in DESIGN_STAGES), strict=True))  # fmt: skip
    last |= {**stages, "sleep_score": DESIGN_SLEEP_SCORE}
    if partial:
        for d in list(days):
            if PARTIAL_GAP[0] <= d <= PARTIAL_GAP[1] or d == WEEK_13 + timedelta(days=1):
                del days[d]
    # Before the four weeks: the usual night, and over the 33 nights before them (in the 60-day window of February
    # 23) a spread that gives the drawn ranges.
    window = [WEEK_13 + timedelta(days=1) - timedelta(days=i) for i in range(1, 61)]
    before = [d for d in window if d < HEALTH_FIRST]
    middle = {"hrv_ms": 63, "resting_hr": 50, "body_battery_high": 81, "stress_avg": 29, "spo2_avg": 96}
    day = HEALTH_DATA_START
    while day < HEALTH_FIRST:
        days[day] = {**middle, "sleep_seconds": 450 * 60, "sleep_score": 82, "body_battery_low": 25, "steps": 11000}
        if date(2026, 12, 19) <= day < before[-1]:
            days[day]["resting_hr"] = 47  # keeps February 17's baseline under 50, so its 54 counts as up
        day += timedelta(days=1)
    # The seven nights before the four weeks give the 7-day HRV baseline the metric mockup draws from January 27.
    for i, v in enumerate(DESIGN_HRV_BEFORE):
        days[HEALTH_FIRST - timedelta(days=len(DESIGN_HRV_BEFORE) - i)]["hrv_ms"] = v
    for name, ((low, high), extremes) in DESIGN_RANGES.items():
        if partial and name in ("stress_avg", "spo2_avg"):
            continue
        drawn = HEALTH_FIRST - timedelta(days=len(DESIGN_HRV_BEFORE) if name == "hrv_ms" else 0)
        known = [row[name] for d, row in days.items() if d in window and d >= drawn and name in row]
        free = [d for d in before if d < drawn]
        for d, v in zip(sorted(free), _crafted(known, low, high, len(free), extremes), strict=True):
            days[d][name] = round(v, 1) if name in ("hrv_ms", "spo2_avg") else round(v)
    for d, row in days.items():
        if partial:
            row.pop("stress_avg", None)
            row.pop("spo2_avg", None)
            row["vo2max_run"] = 50 if d < HEALTH_FIRST else 51
        else:
            row |= {"vo2max_run": 51 if d < HEALTH_FIRST else 52, "vo2max_bike": 53 if d < HEALTH_FIRST else 54}
    # After the design date, the nights the earlier scenario drew (the same random draws), so the Today and Week
    # mockups of later days keep their readiness.
    rng = random.Random(7)
    day = date(2027, 1, 11)
    while day <= today:
        hrv = 63.5 + rng.uniform(-14.5, 14.5)
        sleep = 7 * 3600 + 30 * 60 + rng.randint(-20, 20) * 60
        if (day.toordinal() - 7) % 3:  # the earlier scenario's pattern, a week later
            sleep = 7 * 3600 + 30 * 60
        rhr = 50 + rng.choice((-1, 0, 0, 1))
        battery = rng.randint(70, 90)
        if variant == "low-readiness" and day == WEEK_13 + timedelta(days=2):
            hrv, sleep, rhr, battery = 44, 7 * 3600 + 10 * 60, 58, 31
        if variant == "long-day" and day == WEEK_13 + timedelta(days=5):
            hrv, sleep, rhr, battery = 66, 7 * 3600 + 40 * 60, 49, 84
        if variant in RESTED and day == today:
            days[day] |= {"sleep_seconds": 460 * 60, "sleep_score": 84, "body_battery_high": 81}
        if variant == "key-expiring" and day == today:
            hrv, sleep, rhr, battery = 64, 7 * 3600 + 30 * 60, 50, 80
        if variant in ("overfull", "no-place") and day == WEEK_15:
            hrv = 62  # green, as the Week mockup draws Monday: 55 is under the 60-day range
        if day > WEEK_13 + timedelta(days=1):
            days[day] = {
                "hrv_ms": round(hrv), "sleep_seconds": sleep, "resting_hr": rhr, "body_battery_high": battery,
            }  # fmt: skip
        day += timedelta(days=1)
    return [HealthDay(garmin.SOURCE, d, **row) for d, row in sorted(days.items()) if d <= today]


def _red_sunday(store: Store) -> None:
    """Readiness was red on Sunday, February 14: that day's hard session became easy (Health's readiness history
    counts it)."""
    monday = date(2027, 2, 8)
    schedule = store.schedule(monday)
    hard = [p for p in schedule.placements if p.day == 6 and p.session.intensity is HARD] if schedule else []
    if not hard:
        return
    p = hard[0]
    edits = store.edits(monday)
    edits.changes.append(
        Change(
            rule=Rule.READINESS,
            kind=ChangeKind.EASIER,
            reason="Readiness was red: HRV is below its normal range and resting heart rate is up.",
            session=p.session.id,
            weekday=6,
            window=p.window,
            start=p.start,
            indoor=p.indoor,
            was=f"{p.session.name.lower()} ({p.minutes} min, hard)",
        )
    )
    store.save_edits(monday, edits)


# The Nutrition mockup's four weeks, January 26 to February 22, read from its charts: the energy balance (kcal, intake
# minus the resting estimate and training), carbohydrate eaten (g) and the morning weigh-in (kg) per day.
DESIGN_BALANCE = (
    183, -172, 0, 99, 0, 43, -156, 77, -250, -41, 127, -18, 67, 14, 177, -109, -111, -128, -130, 0, 162, -140,
    -646, 177, -631, 187, -641, -93,
)  # fmt: skip
DESIGN_CARBS = (
    383, 344, 376, 530, 625, 590, 360, 378, 344, 371, 549, 607, 600, 377, 406, 354, 366, 496, 601, 592, 399, 342,
    289, 387, 428, 648, 497, 354,
)  # fmt: skip
DESIGN_WEIGHT = (
    74.5, 74.6, 74.7, 74.6, 74.5, 74.4, 74.7, 74.5, 74.4, 74.1, 74.4, 74.0, 74.0, 74.0, 74.4, 74.1, 73.9, 73.7,
    74.2, 74.3, 74.3, 73.8, 73.7, 73.9, 73.9, 73.9, 73.9, 73.5,
)  # fmt: skip
NUTRITION_FIRST = date(2027, 1, 26)
NOT_LOGGED = date(2027, 2, 11)  # the day with nothing logged (Nutrition, not-logged)
MACROFACTOR_IMPORT = (date(2027, 2, 21), 21)  # the export the weigh-ins up to February 21 came from


def _nutrition(today: date, store: Store) -> list[NutritionDay]:
    """The Nutrition mockup's four weeks: what Health Auto Export sent (food every day, the weigh-in on the 15th) and
    the MacroFactor export (weigh-ins to February 21). Intake is the drawn balance plus what the app counts as
    burned (the resting estimate at the trend weight and the training calories), so it comes to about 2,960 kcal
    and 450 g carbohydrate a day, more than 500 kcal under on February 17, 19 and 21."""
    s = settings()
    rng = random.Random(19)
    days = [NUTRITION_FIRST + timedelta(days=i) for i in range(28)]
    days = [d for d in days if d < today]
    weighed = [NutritionDay("", d, weight_kg=w) for d, w in zip(days, DESIGN_WEIGHT, strict=False)]
    trend = nutrition.weight_trend(weighed)
    training = nutrition.training_kcal_by_day(store.activities_between(NUTRITION_FIRST, today), s)
    # Protein and fat vary from day to day around the mockup's averages, 133 g and 92 g.
    protein = [133 + rng.randint(-11, 11) for _ in days]
    fat = [92 + rng.randint(-8, 8) for _ in days]
    protein[-1] += 133 * len(days) - sum(protein)
    fat[-1] += 92 * len(days) - sum(fat)
    out = []
    for i, day in enumerate(days):
        burned = nutrition.resting_estimate(trend[day], s.body_fat_percent) + training.get(day, 0.0)
        out.append(
            NutritionDay(
                source=health_import.SOURCE,
                day=day,
                calories_kcal=round(burned + DESIGN_BALANCE[i]),
                carbohydrate_g=DESIGN_CARBS[i],
                protein_g=protein[i],
                fat_g=fat[i],
                weight_kg=DESIGN_WEIGHT[i] if day > MACROFACTOR_IMPORT[0] else None,
            )
        )
        if day <= MACROFACTOR_IMPORT[0]:
            out.append(NutritionDay(source=macrofactor.SOURCE, day=day, weight_kg=DESIGN_WEIGHT[i]))
    return out


def _forecast(today: date, now: datetime) -> conditions.Forecast:
    """Week 13's forecast: snow on Tuesday midday, cloud, sun, freezing rain on Friday morning, snow, sun."""
    by_day = {
        1: (-4, -9, 30, 0.0, 0.2, 15, 71),
        2: (-2, -6, 10, 0.0, 0.0, 12, 3),
        3: (-5, -9, 0, 0.0, 0.0, 10, 0),
        4: (0, -4, 80, 1.5, 0.0, 18, 67),
        5: (-3, -7, 40, 0.0, 0.4, 14, 71),
        6: (-6, -10, 0, 0.0, 0.0, 8, 0),
        13: (-2, -7, 20, 0.0, 0.1, 15, 1),  # week 14's Sunday, the session mockup's long run
    }
    hours = []
    start = datetime.combine(today, time(0), TZ).astimezone(UTC)
    for h in range(24 * 14):
        at = start + timedelta(hours=h)
        local = at.astimezone(TZ)
        day = (local.date() - WEEK_13).days
        temp, feels, pop, rain, snow, wind, code = by_day.get(day, (-1, -5, 10, 0.0, 0.0, 12, 2))
        if day == 4 and not 6 <= local.hour < 9:
            pop, rain, code = 30, 0.0, 3
        hours.append(conditions.Hour(at, temp, feels, pop, rain, snow, wind, code))
    loc = settings().location
    return conditions.Forecast(now.astimezone(UTC) - timedelta(hours=1, minutes=30), loc.latitude, loc.longitude, hours)


def _watch(store: Store, today: date, example: bool = False) -> None:
    """Workouts on the watch as the mockups draw them: week 13 sent on Sunday at 18:00 through intervals.icu, the
    sweet-spot intervals and the hill repeats updated this morning after the plan changed, the threshold swim
    failed, and week 14 not sent yet."""
    send_workouts.ensure_tables(store)
    store.save_secret(send_workouts.KEY_NAME, "design-scenario-not-a-key", "9d41", None)
    store.set_state(send_workouts.METHOD_STATE, send_workouts.INTERVALS)
    sunday, update = _at(WEEK_13 - timedelta(days=1), 18), _at(today, 6, 5)
    week = store.schedule(WEEK_13) if example else week_13()[0]
    for n, p in enumerate(p for p in week.placements if send_workouts.is_sent(p.session)):
        sid = p.session.id
        failed = sid == "swim-3"
        store_row = send_workouts.Sent(
            send_workouts.key_of(WEEK_13, sid),
            WEEK_13,
            sid,
            "",
            WEEK_13 + timedelta(days=p.day),
            None if failed else str(1000 + n),
            None if failed else "design-scenario",
            None if failed else sunday,
            update if sid in ("bike-2", "run-2") else None,
            "intervals.icu refused the API key. Check it in Settings." if failed else None,
            update if failed else None,
        )
        send_workouts.save_sent(store, store_row)
    if today >= WEEK_16:  # Today's rest-day state: week 16 sent on its Sunday
        _on_watch(store, week_16())
    last = {
        "at": update.isoformat(),
        "workouts": 8,
        "first": today.isoformat(),
        "last": (today + timedelta(days=6)).isoformat(),
    }
    store.set_state(send_workouts.LAST_SEND_STATE, json.dumps(last))
    _job(store, send_workouts.JOB, update)


def _on_watch(store: Store, schedule: Schedule) -> None:
    """A week's workouts sent on the Sunday before it at 18:00 (Today's rest-day and key-expiring states)."""
    monday = schedule.week_start
    sunday = _at(monday - timedelta(days=1), 18)
    for n, p in enumerate(p for p in schedule.placements if send_workouts.is_sent(p.session)):
        key = send_workouts.key_of(monday, p.session.id)
        day = monday + timedelta(days=p.day)
        row = send_workouts.Sent(
            key, monday, p.session.id, "", day, str(2000 + n), "design-scenario", sunday, None, None, None
        )
        send_workouts.save_sent(store, row)


def _job(store: Store, name: str, at: datetime, ok: bool = True, error: str | None = None) -> None:
    store.save_job_run(JobRun(name, at.astimezone(UTC), at.astimezone(UTC) + timedelta(seconds=20), ok, error))


# The seed


# Settings' commute: home to the office, 15 minutes running or 10 riding, Monday to Thursday, two days a week.
COMMUTE = Commute(
    route="Home to office",
    km=3.2,
    run=True,
    run_minutes=15,
    bike=True,
    bike_minutes=10,
    leave_home=time(8, 30),
    leave_work=time(17),
    days=[0, 1, 2, 3],
    max_days=2,
)


COMMUTE_VARIANTS = ("commute", "commute-whole", "commute-off")


# The effort the watch gave Tuesday's endurance swim.
WATCH_EFFORTS = {"felt": 4, "felt-watch": 3}
LOG_NOTE = "Hot, and my legs were still tired from Sunday."


def _logged(store: Store, s: Settings, variant: str) -> None:
    """No data source, sessions logged by hand (today.html log, session.html log and logged, season.html no-data):
    Monday's technique swim skipped, Monday's strength and this morning's swim done as planned, and in
    ``logged-run`` the run at 35 of 40 minutes, effort 6, with a note. "Not now" on the sources banner."""
    from tri_planner.web import today as today_page

    zone = s.zone()
    logged_at = _local(WEEK_13 + timedelta(days=1), 7, 5)
    week, _ = week_13()
    placed = {p.session.id: p for p in week.placements}

    def log(sid: str, status: str = "done", minutes: int | None = None, effort: int | None = None, at=None, note=None):
        p = placed[sid]
        day = WEEK_13 + timedelta(days=p.day)
        store.save_log(
            SessionLog(
                WEEK_13,
                sid,
                p.session.sport.value,
                p.session.name,
                datetime.combine(day, p.start, tzinfo=zone),
                status,
                0 if status == "skipped" else minutes or p.total_minutes,
                None if status == "skipped" else effort or PLANNED_EFFORT[p.session.intensity.value],
                at or logged_at,
                note,
            )
        )

    log("swim-1", "skipped", at=_local(WEEK_13, 19, 0))
    log("strength-1", at=_local(WEEK_13, 19, 0))
    log("swim-2")
    if variant == "logged-run":
        log("run-3", minutes=35, effort=6, at=_local(WEEK_13 + timedelta(days=1), 8, 2), note=LOG_NOTE)
    store.set_state(today_page.SOURCES_HINT_DISMISSED, (WEEK_13 - timedelta(days=60)).isoformat())


# The "course" variant: a rolling 45 km lap ridden twice, 800 m of climbing in all, and a warm, breezy June day.
COURSE = RaceCourse(
    bike=LegCourse(file_km=45, slopes=[(-0.04, 0.06), (-0.02, 0.32444), (0.0, 0.23112), (0.02, 0.32444), (0.04, 0.06)]),
    run=LegCourse(climb_m=120),
    place=Location(name="Lakeshore", latitude=44.0, longitude=-79.0),
    temperature_c=24,
    humidity_percent=60,
    wind_kmh=15,
)


NO_THRESHOLDS = {
    "thresholds_updated": None,
    "threshold_dates": {},
    "threshold_history": [],
    "ftp_w": None,
    "run_threshold_s_per_km": None,
    "swim_css_s_per_100m": None,
    "threshold_hr": None,
}


# The "tune-ups" variant: a sportive trained through, a sprint with lighter days around it, and a race too close to the
# taper. All made up.
TUNE_UPS = [
    TuneUpRace(
        id="sportive", name="Valley sportive", day=date(2027, 4, 10), type="bike", legs_km={"bike": 90}, priority="C"
    ),
    TuneUpRace(id="sprint", name="River Sprint", day=date(2027, 5, 1), start=time(9, 30), type="sprint", priority="B"),
    TuneUpRace(
        id="ten-k",
        name="Harbour 10 km",
        day=date(2027, 5, 29),
        start=time(9),
        type="run",
        legs_km={"run": 10},
        priority="B",
        minutes=48,
    ),
]


def _race_day(store: Store, s: Settings, variant: str, now: datetime) -> None:
    """The race-day plan's own data: a 7:30 start, what is ticked so far and race day's forecast."""
    if variant == "race-day-empty":
        return
    ticked = ["swim:Wetsuit, if the race allows it", "bike:Helmet", "day:Photo ID and race entry"]
    race_plan_saved.save(store, race_plan_saved.Saved(race=s.race_date, start=time(7, 30), ticked=ticked))
    temperature, feels, humidity = (30.0, 34.0, 65) if variant == "race-day-hot" else (21.0, 22.0, 60)
    hours = dict(zip(race_forecast.HOURLY, ([temperature] * 24, [humidity] * 24, [12.0] * 24), strict=True))
    answer = {"hourly": {**hours, race_forecast.FEELS: [feels] * 24}}
    race_forecast.refresh(store, lambda *_: answer, now.date(), now)


def seed(path: str | Path, variant: str = "base") -> Scenario:
    """A new database at ``path`` for ``variant``. Run it with the clock frozen at the scenario's ``now``."""
    from argon2 import PasswordHasher

    scenario = SCENARIOS[variant]
    # A server secret, as on the instance the mockups draw: Settings can save keys. Not a real secret.
    os.environ.setdefault("TRI_PLANNER_SECRET_KEY", "design-scenario-server-secret-not-a-real-one")
    store = Store(path)
    health_import.ensure_tables(store)
    s = settings()
    if not scenario.set_up:
        # Setup's steps show the answers its mockups draw, as if the athlete had typed them: weaker at swim and
        # bike, a pool and a gym with the same hours every day, a trainer but no treadmill, two hockey nights.
        gym = parse_ranges("5:30–22:00")
        s = s.model_copy(
            update={
                "weaker_sports": ["swim", "bike"],
                "facilities": {
                    **s.facilities,
                    Facility.GYM: FacilityHours(weekdays=gym, weekends=gym),
                    Facility.TRACK: FacilityHours(),
                },
                "home_treadmill": False,
                "activities": [HOCKEY_GAME, HOCKEY_PRACTICE],
            }
        )
        if variant == "setup-running":
            s = s.model_copy(update={"run_limit": RUN_LIMIT.model_copy(update={"since": scenario.today})})
        if variant == "setup-days":
            s = s.model_copy(update=FACILITY_DAYS)
        if variant == "setup-travel":
            s = s.model_copy(update={**SETUP_TRAVEL, "facilities": {**s.facilities, Facility.TRACK: FacilityHours()}})
        if variant == "setup-sport":
            s = s.model_copy(update={"activities": [CLUB_RIDE, SWIM_SQUAD]})
        draft = {}
        for step in first_run.STEPS:
            draft.update(first_run.changes(s, step))
        first_run.save_draft(store, draft)
        store.close()
        return scenario
    if variant in ("overfull", "no-place", "example-overfull"):
        s = s.model_copy(update={"activities": [*s.activities, TOURNAMENT]})
    if variant == "race-day-empty":
        s = s.model_copy(update={**NO_THRESHOLDS, "goal_seconds": None, "body_weight_kg": None})
    if variant in ("course", "race-day", "race-day-hot"):
        s = s.model_copy(update={"course": COURSE})
    if variant == "tune-ups":
        s = s.model_copy(update={"tune_ups": TUNE_UPS})
    if variant == "no-sources":
        s = s.model_copy(update=NO_THRESHOLDS)
    store.save_settings(s)
    store.save_password_hash(PasswordHasher().hash(PASSWORD))
    store.mark_set_up()
    today, now = scenario.today, scenario.now
    if variant != "review-today":
        # Last week's review was already opened, so Today doesn't link to it.
        store.set_state(review_view.SEEN_STATE, (monday_of(today) - timedelta(days=7)).isoformat())

    if variant.startswith("race-day"):
        _race_day(store, s, variant, now)
        store.close()
        return scenario
    w13, e13 = week_13()
    w15, e15 = week_15()
    if variant in RESTED:
        e13.changes = []  # readiness was fine: the run was planned as an easy one
    if scenario.example:
        e13 = example_edits()
    store.save_edits(WEEK_13, e13)
    if variant == "example-overfull":
        # Away the whole weekend, from before its windows open: nothing fits on Saturday or Sunday.
        e15.blocked = [BlockedTime(weekday=d, start=time(6), end=time(20)) for d in (5, 6)]
    store.save_edits(WEEK_15, e15)
    if variant == "no-sources":
        _solve_season(store, {WEEK_1: week_1()})
        return scenario
    if variant == "key-expiring":
        # The next season: only the week shown is stored, and no forecast or nutrition source.
        store.save_settings(s.model_copy(update=KEY_SEASON))
        store.save_schedule(key_week_3())
        for h in _health(today, variant):
            store.save_health(h)
        readiness.refresh(store, HEALTH_START, today)
        store.set_state(garmin.SYNCED_THROUGH, today.isoformat())
        store.save_secret(garmin.KEY_NAME, "design-scenario-not-a-key", "7c2e", today + timedelta(days=14))
        _job(store, garmin.JOB, now.replace(minute=0))
        send_workouts.ensure_tables(store)
        store.save_secret(send_workouts.KEY_NAME, "design-scenario-not-a-key", "9d41", None)
        store.set_state(send_workouts.METHOD_STATE, send_workouts.INTERVALS)
        _on_watch(store, key_week_3())
        store.close()
        return scenario
    if scenario.example:
        if variant == "example-overfull":
            _solve_season(store, {WEEK_16: week_16()}, {WEEK_13: EXAMPLE_SEED, WEEK_15: EXAMPLE_SEED}, variant)
        else:
            _solve_season(store, {WEEK_15: w15, WEEK_16: week_16()}, {WEEK_13: EXAMPLE_SEED}, variant)
        w13 = store.schedule(WEEK_13)
    else:
        _solve_season(store, {WEEK_13: w13, WEEK_15: w15, WEEK_16: week_16()})
    if variant in ("low-readiness", "windows-changed", "away-week", "after-dark"):
        {
            "low-readiness": red_wednesday,
            "windows-changed": thursday_windows,
            "away-week": away_days,
            "after-dark": after_dark,
        }[variant](w13, e13)
        store.save_schedule(w13)
        store.save_edits(WEEK_13, e13)
    if variant in ("decisions", "decided"):
        your_call(w13, e13, variant)
        store.save_schedule(w13)
        store.save_edits(WEEK_13, e13)
    if variant == "no-place":
        w15.decisions = no_place_decisions()
        store.save_schedule(w15)
    if variant in COMMUTE_VARIANTS:
        commute_week(w13, e13, variant)
        store.save_schedule(w13)
        store.save_edits(WEEK_13, e13)
    if variant in ("logged", "logged-run", "review-logged"):
        _logged(store, s, variant)
        store.close()
        return scenario

    # In the link scenarios Tuesday's long run was a ride, linked by hand (or not yet): no run done that day.
    done_by = _at(WEEK_13 + timedelta(days=1), 0) if variant in ("example-link", "example-linked") else now
    history = _history_activities(store, now, scenario.example, done_by)
    if variant in BEHIND:
        sport, late, early = BEHIND[variant]
        history = _fallen_behind(history, sport, WEEK_13 - timedelta(weeks=3), late)
        if early is not None:
            history = _fallen_behind(history, sport, WEEK_13 - timedelta(weeks=6), early)
    for a in history:
        store.save_activity(a)
        if a.source_id == "w13-swim-2" and not scenario.example:
            rated = {"effort": WATCH_EFFORTS[variant]} if variant in WATCH_EFFORTS else {}
            store.save_fit_summary(a.source, a.source_id, {**_swim_laps(), **rated})
    if variant in ("workout", "workout-streets"):
        _recorded(store)
    if variant in ("review", "review-today"):
        _reviewed_week(store)
    if variant == "workout-streets":
        store.save_settings(store.settings().model_copy(update={"route_streets": True}))
    if variant in ("aerobic", "aerobic-few"):
        _aerobic(store, few=variant == "aerobic-few")
    if variant in ("intensity", "intensity-few"):
        _intensity(store, few=variant == "intensity-few")
    if variant in SLOW_SWIMS:
        _threshold_swims(store, SLOW_SWIMS[variant])
    if variant in STEP_UP:
        _easy_rides(store)
    if variant == "paces-used":
        store.save_settings(store.settings().model_copy(update={"swim_css_s_per_100m": 114}))
    if variant == "felt":
        store.save_feel("garmin", "w13-swim-2", Feel(5, "Arms heavy from the third repeat. Slept badly."), now=now)
    if variant == "crowded":
        monday = WEEK_13
        store.save_activity(_activity(RUN, "crowded-run", "Springfield Running", monday, time(16, 56), 23))
        store.save_activity(_activity(BIKE, "crowded-ride", "Springfield Cycling", monday, time(19, 5), 40))
        store.save_activity(_activity(RUN, "crowded-walk", "Springfield Running", monday, time(20, 0), 25))
        tuesday = WEEK_13 + timedelta(days=1)
        store.save_activity(_activity(RUN, "crowded-early", "Springfield Running", tuesday, time(5, 0), 30))
    if variant in ("link", "linked", "example-link", "example-linked"):
        row = replace(
            _activity(RUN, "w13-row", "Indoor rowing", WEEK_13, time(12, 15), 40),
            sport="other",
            type_key="indoor_rowing",
            distance_m=8200,
            avg_power=None,
        )
        ride = replace(
            _activity(BIKE, "w13-ride", "Indoor cycling", WEEK_13 + timedelta(days=1), time(7, 5), 45),
            distance_m=None,
        )
        for a in (row, ride):
            store.save_activity(a)
        if variant == "linked":
            store.link(row, WEEK_13, "swim-1", now=_at(today, 8, 50))
            store.link(ride, WEEK_13, "run-3", now=_at(today, 8, 52))
        if variant == "example-linked":  # the rowing for the missed technique swim, the ride for the long run
            store.link(row, WEEK_13, "swim-1", now=_at(today, 8, 50))
            store.link(ride, WEEK_13, "run-1", now=_at(today, 8, 52))
    if variant == "commute-whole":  # Thursday's threshold swim, done this morning
        swim = _activity(SWIM, "w13-swim-3", "Pool swim", WEEK_13 + timedelta(days=3), time(6, 0), 61)
        store.save_activity(replace(swim, distance_m=2600, avg_hr=146))
    for h in _health(today, variant):
        store.save_health(h)
    readiness.refresh(store, HEALTH_START, today)
    store.set_state(garmin.SYNCED_THROUGH, today.isoformat())
    if variant in ("base", "partial", "example"):
        _red_sunday(store)

    expires = date(2027, 11, 30) if variant != "key-expiring" else today + timedelta(days=14)
    store.save_secret(garmin.KEY_NAME, "design-scenario-not-a-key", "7c2e", expires)
    if variant == "sync-failing":  # good until yesterday 21:00, then three failed tries from 9:00
        _job(store, garmin.JOB, _at(today - timedelta(days=1), 21))
        refused = "Garmin refused the key (401). The key may have been revoked or replaced in Garmin Connect."
        for hour in (9, 10, 11):
            _job(store, garmin.JOB, _at(today, hour), ok=False, error=refused)
    else:
        _job(store, garmin.JOB, now.replace(minute=0))
    _watch(store, today, scenario.example)
    _job(store, weather.FORECAST_JOB, _at(today, 9 if variant == "sync-failing" else 6))
    _job(store, forecast_replan.REPLAN_JOB, _at(today - timedelta(days=1), 18))
    store.set_state(weather.STATE_KEY, _forecast(today, now).to_json())

    if variant not in ("no-nutrition", "patterns-few"):
        days = _nutrition(today, store)
        if variant in RESTED:  # eating enough: no day far under what was burned
            days = [replace(d, calories_kcal=d.calories_kcal + 700) if d.calories_kcal else d for d in days]
        if variant == "nutrition":
            days = [d for d in days if d.source != health_import.SOURCE or d.day != NOT_LOGGED]
            eaten = {"calories_kcal": 1240, "carbohydrate_g": 165, "protein_g": 58, "fat_g": 38}
            days.append(NutritionDay(health_import.SOURCE, today, **eaten))
        health_import.save_days(store, days, {d.day: set(health_import.FIELDS) for d in days})
        if variant in ("base", "example", "nutrition"):
            # The under-fuelling rule acted on Monday for the 17th, 19th and 21st: week 14's hours hold (they are
            # no more than week 13's) and its carbohydrate targets go up.
            week_14 = WEEK_13 + timedelta(days=7)
            hours = next(w.hours for w in season(s) if w.start == week_14)
            edits = store.edits(week_14)
            reason = "You ate well under what you burned on 3 of the last 7 days."
            edits.changes.append(
                Change(rule=Rule.FUELLING, kind=ChangeKind.HOURS, reason=reason, hours=hours, carbs=True)
            )
            store.save_edits(week_14, edits)
        # Health Auto Export last sent at 7:10 (13:10 with today's food); the MacroFactor export was imported on
        # February 21.
        sent, imported = _at(today, 13 if variant == "nutrition" else 7, 10), _at(*MACROFACTOR_IMPORT)
        with store.db:
            store.db.execute(
                "update nutrition_days set updated_at = ? where source = ?", (sent.isoformat(), health_import.SOURCE)
            )
            store.db.execute(
                "update nutrition_days set updated_at = ? where source = ?", (imported.isoformat(), macrofactor.SOURCE)
            )
        with store.db:
            store.db.execute(
                "insert into import_tokens (name, token_hash, last4, created_at) values (?, ?, ?, ?)",
                (health_import.TOKEN_NAME, "0" * 64, "3f9a", _at(date(2027, 1, 25), 20).isoformat()),
            )
        store.set_state(health_import._last_received_key(), _at(today, 7, 10).isoformat())
        # Settings' MacroFactor line: "Last import Feb 21: Jan 1 – Feb 21, 31 workouts" (the record only)
        at = _at(date(2027, 2, 21), 20).isoformat()
        last_import = {"at": at, "source": "macrofactor", "first": "2027-01-01", "last": "2027-02-21", "workouts": 31}
        store.set_state(macrofactor.STATE_KEY, json.dumps({**last_import, "days": 45}))
    if variant in ("patterns", "patterns-few"):
        _key_sessions(store, few=variant == "patterns-few")
    if variant in ("draft", "not-kept"):
        # The draft's re-plan has equally good weeks too (not-kept's dropped strength on Sunday at 10:45 or 11:00):
        # solved the same way every run, the page says the same every run.
        with _one_worker():
            _draft(store, today, variant)
    if variant == "draft-phone":
        from tri_planner.replanning import draft

        week = next(w for w in season(store.settings()) if w.start == WEEK_13)
        # The draft leaves every start it can: the week has the times the mockup draws for what the draft doesn't move.
        starts = {"run-2": time(5, 45), "bike-1": time(7), "run-1": time(7)}
        w13.placements = [replace(p, start=starts.get(p.session.id, p.start)) for p in w13.placements]
        store.save_schedule(w13)
        # Its seed: of the equally good re-plans on the quarter hour, the one closest to the week the mockup drew.
        with _one_worker(CHANGE_SEEDS[variant]):
            draft.move(store, week, today, "s:bike-2", 6, "Evening", 0)
    if variant in COMMUTE_VARIANTS:
        # Set last, so the weeks before 13 and their history stay as the other mockups draw them.
        store.save_settings(store.settings().model_copy(update={"commute": COMMUTE}))
    if variant == "facilities":
        store.save_settings(store.settings().model_copy(update=_facilities_settings()))
    if variant == "open-water":
        update = _facilities_settings()
        water = FacilityHours.from_text("Wed 17:30–20:00", "8:00–11:00")
        update["facilities"] = {**update["facilities"], Facility.OPEN_WATER: water}
        update["travel_minutes"] = {**update["travel_minutes"], Facility.OPEN_WATER: 25}
        store.save_settings(store.settings().model_copy(update=update))
    if variant == "running-limit":
        store.save_settings(store.settings().model_copy(update={"run_limit": RUN_LIMIT}))
    if variant == "calendar":
        _calendar(store, today)
    if variant in ("notify-on", "notify-failing"):
        _notifications(store, now, variant)
    if variant == "agents":
        _agents(store, now)
    if variant == "after-dark":
        store.save_settings(store.settings().model_copy(update={"easy_runs_after_dark": True}))
    if variant == "other-sport":
        hockey = HOCKEY_GAME.model_copy(update={"times": [ActivityTime(weekday=2, start=time(19, 30))]})
        store.save_settings(store.settings().model_copy(update={"activities": [CLUB_RIDE, SWIM_SQUAD, hockey]}))
    if variant == "details":
        details = store.settings().model_copy(update={"show_planner_details": True, "commute": COMMUTE})
        store.save_settings(details)
        week = next(w for w in season(details) if w.start == WEEK_14)
        with _one_worker():
            schedule = plan_week(details, week, store.edits(WEEK_14), previous_week=store.schedule(WEEK_13))
        # The solve's times as the mockup draws them: measured, they change with the machine's load.
        schedule.details["solver"].update(seconds=0.9, solver_seconds=0.5, explain_seconds=0.4)
        store.save_schedule(schedule)
    if variant == "behind-used":
        from tri_planner.replanning import behind_answers

        with _one_worker():
            asked = behind_answers.suggestion(store, today)
            assert asked is not None and behind_answers.accept(store, asked, today, now)
    if variant == "behind-run":
        with _one_worker():
            assert service.resume_running(store, today, now)
    if variant == "step-up-used":
        from tri_planner.replanning import step_up_answers

        with _one_worker():
            asked = step_up_answers.suggestion(store, today)
            assert asked is not None and step_up_answers.accept(store, asked, today, now)
    if scenario.example and WEEK_13 <= today < WEEK_14:
        # The morning's sync re-plans the week around what was done, as the app does: the week the example shows.
        week = next(w for w in season(store.settings()) if w.start == WEEK_13)
        with _one_worker(EXAMPLE_SEED):
            service.solve_week(store, week, today, now=now)
    if variant in ("example-commute", "example-commute-off"):
        # The commute saved in Settings this morning: the weeks not over re-plan around it, as a save does.
        with _one_worker(EXAMPLE_SEED):
            service.save_and_replan(
                store, store.settings(), store.settings().model_copy(update={"commute": COMMUTE}), today, now
            )
    if variant in ("example-calendars", "example-calendar-hidden"):
        with _one_worker(EXAMPLE_SEED):
            _own_calendars(store, today, now, variant)
    store.close()
    if variant in EXAMPLE_CHANGES:
        with _one_worker(CHANGE_SEEDS.get(variant, EXAMPLE_SEED)), _the_app(path) as client:
            EXAMPLE_CHANGES[variant](client)
    return scenario


# The calendar mockup's link: an invented token, not one the app made.
CALENDAR_TOKEN = "Xq7mR2vLp9TzKc4WnB8hJd3FsY6aGe5U"


def _calendar(store: Store, today: date) -> None:
    """The calendar link on, as Settings' calendar-on state draws it: fetched today at 6:58, 112 sessions, Feb 8 –
    Jun 13."""
    box = secret_box_from_env()
    store.save_secret(calendar_feed.SECRET, box.encrypt(CALENDAR_TOKEN), CALENDAR_TOKEN[-4:], None)
    fetched = {"at": _local(today, 6, 58).isoformat(), "count": 112, "first": "2027-02-08", "last": "2027-06-13"}
    store.set_state(calendar_feed.FETCHED_STATE, json.dumps(fetched))


def _ics(*events: tuple[str, date, str, str, str, bool]) -> bytes:
    """A made-up calendar file: each event's UID, day, start, end, title, and whether it repeats every week."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Design scenario//EN"]
    for uid, day, start, end, title, weekly in events:
        a, b = (datetime.combine(day, parse_clock(t), TZ).astimezone(UTC) for t in (start, end))
        lines += ["BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20270101T000000Z", f"DTSTART:{a:%Y%m%dT%H%M%SZ}"]
        lines += [f"DTEND:{b:%Y%m%dT%H%M%SZ}", f"SUMMARY:{title}", *(["RRULE:FREQ=WEEKLY"] if weekly else [])]
        lines.append("END:VEVENT")
    return "\r\n".join([*lines, "END:VCALENDAR", ""]).encode()


def _notifications(store: Store, now: datetime, variant: str) -> None:
    """Notifications through a made-up server at home, or refused by one. Nothing is sent."""
    notices.ensure_tables(store)
    failing = variant == "notify-failing"
    chosen = notices.Prefs(server="https://ntfy.example.com" if failing else "http://192.168.1.20:8080")
    token = "" if failing else "tk_madeupfordesigns0000h2vq"
    notifications.save(store, secret_box_from_env(), chosen, "madeupfordesigns00000000k7rt", token)
    at = now - timedelta(hours=13, minutes=28)
    error = "The server refused it: check the topic, and whether it needs an access token." if failing else None
    notifications._remember(store, at, error)


def _own_calendars(store: Store, today: date, now: datetime, variant: str) -> None:
    """The athlete's own calendars, added this morning by invented links, and read without a network."""
    box = secret_box_from_env()
    tuesday, friday, saturday = (WEEK_13 + timedelta(days=d) for d in (1, 4, 5))
    files = {
        "https://calendar.example/personal/k3Vd": _ics(
            ("review", WEEK_13 + timedelta(days=2), "17:00", "19:00", "Quarterly review", False),
            ("dinner", friday, "18:30", "21:00", "Dinner with friends", False),
            ("market", saturday, "8:00", "10:00", "Farmers market", True),
        ),
        "https://calendar.example/team/p8Wn": _ics(("game", tuesday, "19:45", "21:15", "Hockey vs. Rovers", True)),
    }
    sources = [
        calendars.CalendarSource(
            id="personal",
            name="Personal",
            rules=[calendars.NameRule(contains="lunch", what="ignored")],
        ),
        calendars.CalendarSource(
            id="team", name="Team", meaning=calendars.Meaning(what="activity", same="hockey-game")
        ),
    ]
    for source, link in zip(sources, files, strict=True):
        calendar_sync.add(store, box, source, link, today, now, files.__getitem__)
    calendar_sync.replan(store, today, now, lead="You added Personal and Team to your calendars.")
    _job(store, calendar_sync.JOB, now.replace(minute=15))
    if variant == "example-calendar-hidden":
        week = next(w for w in season(store.settings()) if w.start == WEEK_13)
        dinner = next(i for i in store.edits(WEEK_13).calendar if i.title == "Dinner with friends")
        calendar_sync.hide(store, week, dinner.key, False, today, now)
        failing = store.calendar_status("team")
        store.save_calendar_status(
            "team",
            replace(failing, error="The link no longer works. Copy a new one from the calendar.", failing_since=now),
        )


def _draft(store: Store, today: date, variant: str) -> None:
    """The draft week the Week mockups draw: two moves, and in not-kept a third that breaks a rule across days."""
    from tri_planner.replanning import draft

    week = next(w for w in season(store.settings()) if w.start == WEEK_13)
    draft.move(store, week, today, "s:strength-2", 3, "Morning", 1)
    # The long run to Saturday morning, with the long ride moved to make room, as the mockups draw it. Dropped there
    # in the app it is a swap with the long ride (the same placements, marked "Swapped"), so it is written in.
    settings = store.settings()
    schedule, things = draft.movable_now(store, week, today)
    saturday = next(w for w in week_windows(settings, store.edits(week.start))[5] if w.name == "Morning")
    before_ride = draft.slots(settings, schedule, things["s:run-1"], 5, saturday, settings.changeover_minutes)[0]
    current, _ = draft.current(store, week, today)
    was = next(p for p in store.schedule(week.start).placements if p.session.id == "run-1")
    current.moves.append(
        DraftMove(
            session="run-1",
            weekday=5,
            window="Morning",
            start=before_ride.start,
            from_weekday=was.day,
            from_start=was.start,
        )
    )
    draft._save(store, week, current, today)
    if variant == "not-kept":
        # Strength on Wednesday, next to the strength placed on Thursday. Dragging refuses it straight away (the
        # placed strength stays where it is), so the move is written into the draft as it was offered before.
        settings = store.settings()
        wednesday = next(w for w in week_windows(settings, store.edits(week.start))[2] if w.name == "Morning")
        # At 6:25, where it was offered before the easy run with strides waited for daylight (fast running stays in
        # daylight, `options.dark_cost`): it now starts at 7:05, so Wednesday morning offers strength only 5:45,
        # and the draft would drop it there for want of room instead of for the strength days rule.
        assert wednesday.start <= time(6, 25)
        was = next(p for p in store.schedule(week.start).placements if p.session.id == "strength-3")
        current, _ = draft.current(store, week, today)
        current.moves.append(
            DraftMove(
                session="strength-3",
                weekday=2,
                window="Morning",
                start=time(6, 25),
                from_weekday=was.day,
                from_start=was.start,
            )
        )
        draft._save(store, week, current, today)


def describe() -> str:
    return json.dumps({name: {"now": s.now.isoformat(), "set_up": s.set_up} for name, s in SCENARIOS.items()}, indent=1)


DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def week_text(variant: str = "example", monday: date = WEEK_13) -> str:
    """A scenario's week as its drawings draw it: each session and other activity by day with its window, time,
    length and place, then what was dropped and the trade-offs. Seeded with the clock at the scenario's time."""
    import tempfile

    import time_machine

    scenario = SCENARIOS[variant]
    with tempfile.TemporaryDirectory() as folder, time_machine.travel(scenario.now, tick=False):
        db = Path(folder) / "scenario.db"
        seed(db, variant)
        store = Store(db)
        schedule = store.schedule(monday)
        if (draft := store.draft(monday)) is not None:
            schedule = draft[1]
        store.close()
    things = [(p.day, p.start, p) for p in schedule.placements] + [(f.day, f.start, f) for f in schedule.fixed]
    lines = [f"Week of {monday:%B %-d, %Y}, scenario {variant}"]
    for day, start, x in sorted(things, key=lambda t: (t[0], t[1])):
        end = (datetime.combine(monday, start) + timedelta(minutes=x.minutes)).time()
        if isinstance(x, Placement):
            s = x.session
            tags = [s.intensity.value] + [t for t in ("key", "long") if getattr(s, t)]
            where = "indoors" if x.indoor else "outdoors"
            what = f"{s.id:<11} {s.name} · {x.minutes} min · {where} · {', '.join(tags)}"
            if x.mark:
                what += f" · {x.mark} {x.mark_from or ''}".rstrip()
            window = x.window
        else:
            what, window = f"{x.kind.value:<11} {x.label}", ""
        lines.append(f"{DAY_NAMES[day]} {window:<8} {start:%H:%M}–{end:%H:%M}  {what}")
    lines += [f"Dropped: {s.id} {s.name}" for s in schedule.dropped]
    lines += [f"Not kept: {sid}: {why}" for sid, why in schedule.not_kept.items()]
    lines += [f"Trade-off: {t}" for t in schedule.tradeoffs]
    return "\n".join(lines)


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] != ["week"]:
        raise SystemExit("uv run scripts/design_scenario.py week [scenario] [monday, YYYY-MM-DD]")
    args = sys.argv[2:]
    print(week_text(args[0] if args else "example", date.fromisoformat(args[1]) if len(args) > 1 else WEEK_13))
