"""What the week says about itself, in the athlete's words: the Trade-offs lines (`explain`) and the phrases the pages
share with them.

- why a hard session shares a long day (`hard_with_long_note`) or a hard other activity's day
  (`hard_on_activity_note`);
- where the trip to a place sets a start (`travel_notes`), and why sessions are, or aren't, on the commute
  (`commute_notes`);
- what is outdoors in the dark (`dark_words`) or not kept in daylight because no town is set (`NO_TOWN`);
- the races on the way to the main one (`race_note`), and the activity that left no day for a long session
  (`blocked_words`), with how to take it out of the week (`comes_back`).

Nothing here changes the week. Pure.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from ..core.settings import DAY_NAMES, DIRECTION_LABELS, FACILITY_LABELS, Settings
from ..core.wording import format_clock
from . import tune_ups
from .dropped import blocking_event
from .options import LATE, STEP, dark_cost, day_light, leg_in_dark, run_in_dark
from .sessions import Session, Sport
from .venues import at_home, home_hours_words, indoor_place, placement_place
from .week_rules import (
    SPORT_WORDS,
    _and,
    full_day,
    hard_effort,
    leg_test,
    not_fresh,
    race_closes,
    race_eve_events,
    test_after,
)
from .week_types import DayBefore, FixedEvent, FixedKind, Placement, Schedule, _uses, clock, minute_of
from .workouts import brick_run

# An other activity's sport in words, for "counts as".
SPORT_NOUNS = {"swim": "swimming", "bike": "riding", "run": "running"}


# The muscles a threshold test needs fresh, in a sentence: "it would tire the legs the run test needs fresh".
MUSCLE_WORDS = {Sport.SWIM: "the arms and shoulders", Sport.BIKE: "the legs", Sport.RUN: "the legs"}


def named_test(session: Session) -> str:
    """ "the run test"."""
    return f"the {session.sport.value} test"


def comes_back(f: FixedEvent, what: str) -> str:
    """How to take an other activity out of this week, and ``what`` that does: one from the athlete's calendar is
    hidden, any other is removed under Other activities this week."""
    if f.race:
        return f"Change {f.label} under Other races in Settings {what}"
    if f.calendar:
        return f"Hide {f.label} (from your calendar) {what}"
    return f"Remove the {f.label} for this week under Other activities this week {what}"


def blocked_words(f: FixedEvent) -> str:
    """Why an activity left no day for a long session, in a phrase."""
    day = DAY_NAMES[f.day]
    if f.legs and f.day < 6:
        return (
            f"the {f.label} on {day} leaves no day for it: it tires the legs, so {DAY_NAMES[f.day + 1]} can't hold a"
            f" long session, and {day} has no room for it around the {f.label}"
        )
    return f"the {f.label} on {day} takes the only window long enough for it"


def race_note(f: FixedEvent) -> str:
    """The Trade-offs line of a race on the way to the main one."""
    day = DAY_NAMES[f.day]
    if f.race == "B":
        return f"{f.label} on {day} is a B race: nothing else goes on its day."
    if not f.counts_as:
        return (
            f"{f.label} on {day} is a C race, trained through: no planned session was left for it to take the place of."
        )
    *others, last = [name[:1].lower() + name[1:] for name in f.counts_as.split(" and ")]
    what = f"{', '.join(others)} and {last}" if others else last
    alone = " or ".join(SPORT_NOUNS[s] for s in f.alone)
    return f"{f.label} on {day} is a C race, trained through: it takes the place of the week's {what}." + (
        f" No planned session was left for its {alone}." if alone else ""
    )


def explain(
    settings: Settings,
    schedule: Schedule,
    *,
    elsewhere: set[int] | frozenset[int] = frozenset(),
    kept: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Plain-language list of every soft rule the week breaks. ``elsewhere``: days away in another time zone, where
    home's daylight doesn't apply (`ScheduleRequest.elsewhere`). ``kept``: the sessions the athlete kept where they
    are (`ScheduleRequest.kept`)."""
    notes: list[str] = []
    hard = [False] * 7
    hard_activity: list[str | None] = [None] * 7
    count = [0] * 7
    for f in schedule.fixed:
        hard[f.day] |= f.hard
        if f.hard_activity:
            hard_activity[f.day] = f.label
        count[f.day] += f.counts_as_session
    for p in schedule.placements:
        hard[p.day] |= hard_effort(p.session)
        count[p.day] += 1

    for s in [p.session for p in schedule.placements] + schedule.dropped:
        if s.trade_off:  # the plan folded a session too short to be worth doing into this one (`races.fit_sport`)
            notes.append(s.trade_off)
    notes += tune_ups.week_notes(settings, schedule.week_start, (schedule.raced or {}).get("first_open", 0))
    for f in schedule.fixed:
        if f.race:
            notes.append(race_note(f))
        elif f.kind is FixedKind.ACTIVITY and f.sport:
            noun = SPORT_NOUNS[f.sport]
            if f.counts_as:
                what = "the week's long session" if f.long else f.counts_as[:1].lower() + f.counts_as[1:]
                notes.append(f"{f.label} on {DAY_NAMES[f.day]} counts as {what}: {f.minutes} min of {noun}.")
            else:
                notes.append(
                    f"{f.label} on {DAY_NAMES[f.day]} adds {f.minutes} min of {noun}: no planned session was left for"
                    " it to take the place of."
                )
    for f in race_eve_events(settings, schedule):
        why = "hard and tires the legs" if f.hard and f.legs else "hard" if f.hard else "tires the legs"
        race = tune_ups.name_on(settings, schedule.week_start + timedelta(days=f.day + 1)) or "the race"
        notes.append(
            f"{f.label} on {DAY_NAMES[f.day]} is the day before {race}, and {why}. "
            f"{comes_back(f, 'to race on fresh legs')}."
        )
    tests = {p.day: p for p in schedule.placements if p.session.test}
    for s in schedule.dropped:
        if (day := schedule.test_drops.get(s.id)) is not None and day in tests:
            test = tests[day]
            needs = f"{MUSCLE_WORDS[test.session.sport]} {named_test(test.session)} on {DAY_NAMES[day]} needs fresh"
            why = f"it would tire {needs}, and no other day this week fit it"
            if settings.strength_fixed:
                why += "; your strength program is fixed, so it doesn't switch to other muscles"
            notes.append(f"Dropped: {s.name} ({s.minutes} min): {why}.")
            continue
        if settings.run_limit is not None and s.sport is Sport.RUN:
            why = "running is limited, so runs need a rest day between them, and no other day fit it"
            notes.append(f"Dropped: {s.name} ({s.minutes} min): {why}.")
            continue
        if (f := blocking_event(schedule, s.id)) is not None:
            notes.append(
                f"Dropped: {s.name} ({s.minutes} min): {blocked_words(f)}. {comes_back(f, 'and it comes back')}."
            )
            continue
        if why := schedule.drop_reasons.get(s.id):
            notes.append(f"Dropped: {s.name} ({s.minutes} min). {why}.")
        else:
            notes.append(f"Dropped: {s.name} ({s.minutes} min). No window fit it without breaking a rule.")
    for p in schedule.placements:
        day = DAY_NAMES[p.day]
        if p.shortened:
            notes.append(f"Shortened: {p.session.name} on {day} to {p.minutes} min to fit the window.")
        if p.session.long and p.session.day is not None:
            if p.day != p.session.day:
                notes.append(f"{p.session.name} is on {day}, not your long-run day ({DAY_NAMES[p.session.day]}).")
        elif p.session.long and p.day < 5:
            notes.append(f"{p.session.name} is on a weekday ({day}).")
        if p.weather_penalty and p.run_outdoors:
            notes.append(
                f"{p.session.name} on {day}: the run off the bike is outdoors despite a poor forecast, with no "
                "treadmill, gym or track for it then."
            )
        elif p.weather_penalty and p.session.id in kept:
            notes.append(f"{p.session.name} on {day} is outdoors despite a poor forecast, where you put it.")
        elif p.weather_penalty:
            notes.append(f"{p.session.name} on {day} is outdoors despite a poor forecast.")
        light = None if p.day in elsewhere else day_light(settings, schedule.week_start, p.day)
        month = (schedule.week_start + timedelta(days=p.day)).month
        start, end = minute_of(p.start), minute_of(p.start) + p.minutes
        after_dark = None
        # Outdoors, would it be in the dark the daylight rule counts? Easy running in the dark with
        # `Settings.easy_runs_after_dark` isn't: the athlete chose it.
        if light is not None and dark_cost(settings, p.session, light, start, p.minutes, True):
            after_dark = dark_words(light, start, end)
        # Fast running out in the dark only as a last resort: said plainly.
        fast_dark = None
        if run_in_dark(settings, p, light) and light is not None:
            run_start = end - brick_run(p.minutes) if p.session.sport is Sport.BRICK else start
            words = dark_words(light, run_start, end)
            home = None if p.away else home_hours_words(settings, p.session, p.day, start, end)
            part = ": the run off the bike is" if p.session.sport is Sport.BRICK else " is"
            fast_dark = f"{p.session.name} on {day}{part} outdoors {words}: no daylight or treadmill time this week" + (
                f" ({home})." if home else "."
            )
        if p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK):
            if p.session.sport is Sport.RUN or settings.ride_outdoors(month):
                why = f": outdoors it would be {after_dark}" if after_dark else ""
                if p.run_outdoors:
                    notes.append(f"{p.session.name} on {day}: the ride is indoors{why}, the run off the bike outdoors.")
                else:
                    notes.append(f"{p.session.name} on {day} moved indoors{why}.")
            if fast_dark:
                notes.append(fast_dark)
            if not p.away and (hours := _home_edge(settings, p)):
                notes.append(f"{p.session.name} on {day} {hours}.")
            elif (
                not p.away
                and (there := indoor_place(settings, p)) is not None
                and (home := home_hours_words(settings, p.session, p.day, start, end))
            ):
                notes.append(f"{p.session.name} on {day} is at the {FACILITY_LABELS[there].lower()}: {home}.")
        elif fast_dark:
            notes.append(fast_dark)
        elif after_dark:
            home = None if p.away else home_hours_words(settings, p.session, p.day, start, end)
            notes.append(f"{p.session.name} on {day} is outdoors {after_dark}" + (f": {home}." if home else "."))
        elif (
            p.minutes
            and not p.away
            and p.session.sport in (Sport.BIKE, Sport.BRICK)
            and not settings.ride_outdoors(month)
            and (home := home_hours_words(settings, p.session, p.day, start, end))
        ):
            notes.append(f"{p.session.name} on {day} is outdoors out of season: {home}.")
        if p.session.long and p.minutes and minute_of(p.start) >= LATE:
            notes.append(f"{p.session.name} on {day} starts at {format_clock(p.start)}, not in the morning.")
        if p.session.long and p.minutes:
            lifted = next(
                (
                    q
                    for q in schedule.placements
                    if q.day == p.day
                    and q.session.sport is Sport.STRENGTH
                    and q.minutes
                    and minute_of(q.start) < minute_of(p.start)
                ),
                None,
            )
            if lifted is not None:
                notes.append(f"{p.session.name} on {day} comes after {lifted.session.name} the same day.")
        long_day = any(q.session.long for q in schedule.placements if q.day == p.day)
        if p.session.sport is Sport.STRENGTH and not hard[p.day] and not long_day:
            notes.append(f"Strength on {day} falls on an easy day.")
        if hard_effort(p.session) and (
            game := next((f for f in schedule.fixed if f.day == p.day and f.hard_activity), None)
        ):
            notes.append(hard_on_activity_note(schedule, p, game))
        if p.day > 0 and hard_activity[p.day - 1] and p.session.key and not p.session.test:
            notes.append(f"{p.session.name} on {day} comes the day after {hard_activity[p.day - 1]}, a hard activity.")
        if reason := not_fresh(schedule, p):
            fresh = "on fresh legs" if leg_test(p.session) else "fresh"
            notes.append(f"{p.session.name} on {day} isn't {fresh}: {reason}, so the result may read low.")
        elif (first := test_after(schedule, p)) is not None:
            other = first.session.name[:1].lower() + first.session.name[1:]
            notes.append(
                f"{p.session.name} on {day} comes after the {other} the same day, not first: the result may read low."
            )
        elif filled := full_day(schedule, p):
            note = f"{p.session.name} on {day} shares a full day with {_and(filled)}: a test goes best on a quiet day."
            switched = next((q for q in schedule.placements if q.day == p.day and q.session.switched_from), None)
            if switched is not None:
                note += f" Strength that day is {switched.session.part} instead of {switched.session.switched_from}"
                note += f", so it leaves {MUSCLE_WORDS[p.session.sport]} the test needs fresh."
            notes.append(note)
        if p.session.fresh and not p.session.test:
            earlier = next(
                (
                    q
                    for q in schedule.placements
                    if q.day == p.day
                    and q.session.sport is Sport.STRENGTH
                    and q.session.legs
                    and minute_of(q.start) < minute_of(p.start)
                ),
                None,
            )
            if earlier is not None:
                notes.append(f"{p.session.name} on {day} comes after {earlier.session.name} the same day.")
    before = schedule.before or DayBefore()
    if before.hard and hard[0]:
        notes.append("Hard days back to back: last Sunday and Monday.")
    for p in schedule.placements:
        if p.day == 0 and before.hard_activity and p.session.key and not p.session.test:
            notes.append(f"{p.session.name} on Mon comes the day after a hard activity.")
    for day in range(7):
        todays = [p for p in schedule.placements if p.day == day]
        long = next((p for p in todays if p.session.long), None)
        stacked = next((p for p in todays if p.session.endurance and p.session.hard and not p.session.long), None)
        if long is not None and stacked is not None:
            notes.append(hard_with_long_note(schedule, stacked, long))
    for day in range(6):
        if hard[day] and hard[day + 1]:
            notes.append(f"Hard days back to back: {DAY_NAMES[day]} and {DAY_NAMES[day + 1]}.")
    for day in range(7):
        if count[day] >= 3:
            notes.append(f"{DAY_NAMES[day]} has {count[day]} sessions.")
    notes += commute_notes(settings, schedule)
    notes += travel_notes(settings, schedule)
    if settings.location is None and any(outdoors(p) for p in schedule.placements):
        notes.append(NO_TOWN)
    return notes


def trip_words(settings: Settings, before: Placement, after: Placement) -> str | None:
    """ "15 min to the gym", "20 min home from the pool and 15 min to the gym": the travel between two sessions in a
    window, one after the other, at places in different buildings; None when there is none."""
    a, b = placement_place(settings, before), placement_place(settings, after)
    if settings.building(a) == settings.building(b):
        return None
    parts = []
    if back := settings.travel_to(a):
        parts.append(f"{back} min home from the {FACILITY_LABELS[a].lower()}")
    if there := settings.travel_to(b):
        parts.append(f"{there} min to the {FACILITY_LABELS[b].lower()}")
    return " and ".join(parts) or None


def travel_notes(settings: Settings, schedule: Schedule) -> list[str]:
    """Where the trip to or from a place sets a session's start: "Strength: full body on Tue at 7:25: 15 min to the
    gym after the easy run." (`Settings.travel_minutes`)."""
    if not settings.travels:
        return []
    gap = settings.changeover_minutes
    notes = []
    by_window: dict[tuple[int, str], list[Placement]] = defaultdict(list)
    for p in schedule.placements:
        if p.minutes and not p.away:
            by_window[(p.day, p.window)].append(p)
    for (day, _), placed in by_window.items():
        placed.sort(key=lambda p: p.start)
        for before, after in zip(placed, placed[1:], strict=False):
            words = trip_words(settings, before, after)
            if words is None:
                continue
            a, b = placement_place(settings, before), placement_place(settings, after)
            need = gap + settings.travel_to(a) + settings.travel_to(b)
            if minute_of(after.start) - (minute_of(before.start) + before.minutes) < need + STEP:
                other = before.session.name[:1].lower() + before.session.name[1:]
                notes.append(
                    f"{after.session.name} on {DAY_NAMES[day]} at {format_clock(after.start)}: {words} after the"
                    f" {other}."
                )
    return notes


def _home_edge(settings: Settings, p: Placement) -> str | None:
    """ "starts at 7:00: home training starts at 7:00" for a session at home placed at the edge of the home training
    hours where its window reaches past them, so the hours set its time; None otherwise."""
    hours = settings.home_on(p.day)
    if hours is None or not at_home(settings, p.day, p.session.sport, True):
        return None
    window = next((w for w in settings.windows(p.day) if w.name == p.window), None)
    if window is None:
        return None
    for r in hours:
        if p.start == r.start and window.start < r.start:
            return f"starts at {format_clock(p.start)}: home training starts at {format_clock(r.start)}"
        if p.end == r.end and window.end > r.end:
            return f"ends at {format_clock(p.end)}: home training ends at {format_clock(r.end)}"
    return None


def _kept_off(schedule: Schedule, p: Placement) -> list[str]:
    """What keeps a hard session off each other day of the week: "Mon and Sat already have a hard session"."""
    before = schedule.before or DayBefore()
    hard = [False] * 7
    for f in schedule.fixed:
        hard[f.day] |= f.hard
    for q in schedule.placements:
        if q is not p:
            hard[q.day] |= hard_effort(q.session)
    rehearsal = {q.day for q in schedule.placements if q.session.rehearsal}
    word = SPORT_WORDS[p.session.sport]
    # Each reason, singular and plural, with the days it keeps the session off.
    reasons: dict[tuple[str, str], list[int]] = {}
    for day in range(7):
        if day == p.day or race_closes(schedule.fixed, day):
            continue
        here = [q for q in schedule.placements if q.day == day]
        if hard[day]:
            why = ("already has a hard session", "already have a hard session")
        elif any(_uses(p.session) & _uses(q.session) for q in here):
            why = (f"already has a {word}", f"already have a {word}")
        elif day + 1 in rehearsal:
            why = ("is the day before the race rehearsal brick", "are the day before the race rehearsal brick")
        elif (day > 0 and hard[day - 1]) or (day == 0 and before.hard) or (day < 6 and hard[day + 1]):
            why = ("is next to a hard day", "are next to a hard day")
        else:
            why = ("has no window it fits without breaking another rule", "have no window it fits")
        reasons.setdefault(why, []).append(day)
    return [
        f"{_and([DAY_NAMES[d] for d in days])} {one if len(days) == 1 else many}"
        for (one, many), days in reasons.items()
    ]


def _lower(name: str) -> str:
    return name[:1].lower() + name[1:]


def hard_with_long_note(schedule: Schedule, p: Placement, long: Placement) -> str:
    """Why a hard session shares the long session's day: what keeps it off each other day of the week."""
    parts = _kept_off(schedule, p)
    note = f"{DAY_NAMES[p.day]} has {_lower(p.session.name)} on the same day as the {_lower(long.session.name)}"
    return f"{note}: {'; '.join(parts)}." if parts else f"{note}."


def hard_on_activity_note(schedule: Schedule, p: Placement, activity: FixedEvent) -> str:
    """Why a hard session (or the race rehearsal) shares a hard activity's day (`Penalties.hard_on_activity_day`):
    two hard efforts in one day, and what keeps it off each other day."""
    parts = _kept_off(schedule, p)
    note = (
        f"{p.session.name} on {DAY_NAMES[p.day]} shares the day with {activity.label}, a hard activity: two hard "
        "efforts in one day"
    )
    return f"{note}, because {'; '.join(parts)}." if parts else f"{note}."


# Daylight needs coordinates (`day_light`): without a town, outdoor sessions can land in the dark unremarked.
NO_TOWN = (
    "Outdoor runs and rides aren't kept in daylight this week: no town is set. "
    "Set one in Settings (Location and units) and they will be."
)


def outdoors(p: Placement) -> bool:
    """Whether a placement has an outdoor run or ride in a window: the part the daylight rule looks at."""
    return bool(p.minutes) and not p.indoor and p.session.sport in (Sport.RUN, Sport.BIKE, Sport.BRICK)


def dark_words(light: tuple[int, int], start: int, end: int) -> str | None:
    """ "after dark (sunset 16:43)", "before sunrise (7:48)": when ``start``–``end`` isn't in daylight, or None."""
    rise, set_ = light
    if rise == set_:
        return "in the dark (the sun doesn't rise)"
    if start < rise:
        return f"before sunrise ({format_clock(clock(rise))})"
    if end > set_:
        return f"after dark (sunset {format_clock(clock(set_))})"
    return None


def describe_parts(p: Placement) -> str:
    """ "15 min to work, 25 min at 17:30": a session's commute legs and the rest in a window."""
    words = []
    for part in p.parts:
        if part.leg is not None:
            words.append(f"{part.minutes} min {part.leg.label.lower()}")
        else:
            words.append(f"{part.minutes} min at {format_clock(part.start)}")
    return ", ".join(words)


def commute_notes(settings: Settings, schedule: Schedule) -> list[str]:
    """Why sessions are, or aren't, on the commute this week."""
    commute = settings.commute
    if commute is None:
        return []
    notes = []
    for p in schedule.placements:
        if not p.legs:
            continue
        day = DAY_NAMES[p.day]
        note = f"{p.session.name} on {day} goes on the commute: {describe_parts(p)}."
        if p.total_minutes != p.session.minutes:
            note += f" That is {p.total_minutes} min (plan {p.session.minutes}): a leg always takes its usual time"
            gave = [q for q in schedule.placements if q.trimmed and q.session.sport is p.session.sport]
            if p.total_minutes > p.session.minutes and gave:
                note += ", so " + " and ".join(
                    f"{q.session.name} on {DAY_NAMES[q.day]} is {q.trimmed} min shorter" for q in gave
                )
            note += "."
        notes.append(note)
    light = [day_light(settings, schedule.week_start, d) for d in range(7)]
    for p in schedule.placements:
        if p.legs and p.session.sport is Sport.BIKE:
            dark = [leg for leg in p.legs if leg_in_dark(light[p.day], leg)]
            if dark:
                way = " and ".join(DIRECTION_LABELS[leg.direction].lower() for leg in dark)
                notes.append(f"{p.session.name} on {DAY_NAMES[p.day]}: the ride {way} is in the dark. Use lights.")
    return notes


def times_of(item: Placement | FixedEvent) -> str:
    """ "6:00–7:00", or "23:30–1:30" for an event that runs past midnight."""
    end = item.real_end if isinstance(item, FixedEvent) else item.end
    return f"{format_clock(item.start)}–{format_clock(end)}"
