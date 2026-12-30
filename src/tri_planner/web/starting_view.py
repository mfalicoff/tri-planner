"""How the plan's first weeks were sized, in words, and what a save that starts a new season says."""

from __future__ import annotations

from datetime import date

from ..core.settings import (
    Settings,
)
from ..core.wording import hours_minutes
from ..planning.plan import (
    RAMP_PER_WEEK,
    RUN_RAMP_PER_WEEK,
    measured_running,
    own_starting_hours,
    season,
    started_weeks,
    starting_hours,
)
from ..planning.sessions import Phase, monday_of
from ..replanning.service import (
    unmeasured_reason,
)
from ..storage.store import Store


def new_season_text(settings: Settings) -> str:
    """What a save that started a new season did: "Saved. A new season starts Monday, June 14: 2 recovery weeks after
    Lakeshore 70.3, then 17 weeks counted back from Monsoon Olympic. The finished season stays on the Season page."
    """
    weeks = season(settings)
    after = sum(1 for w in weeks if w.after_race)
    text = f"Saved. A new season starts {settings.plan_start:%A, %B %-d}"
    if after and settings.post_race is not None:
        name = settings.post_race.race_name or "your race"
        text += f": {after} recovery {'week' if after == 1 else 'weeks'} after {name}, then"
    else:
        text += ":"
    rest = len(weeks) - after
    text += f" {rest} {'week' if rest == 1 else 'weeks'} counted back from {settings.race_name or 'your race'}."
    return text + " The finished season stays on the Season page."


def starting_hint(store: Store, settings: Settings, today: date) -> str:
    """Settings' line under Starting fitness: which figure the plan uses, the athlete's own or the measured one (with
    the week it applies from, if the plan had already started), the measured figure or why there is none
    (`service.unmeasured_reason`), and what to do."""
    volume, override = settings.starting_volume, settings.starting_hours_override
    if volume is None:
        measured = unmeasured_reason(store, settings, today)
    else:
        measured = f"Measured from your synced training: {volume.hours:g} h a week"
        measured += f", {volume.other_hours:g} h of it other cardio at a reduced weight." if volume.other_hours else "."
    if override is not None and own_starting_hours(settings) is None:
        # Set once weeks are finished: they, not the figure, are where the plan goes on from (`plan.season`).
        return (
            f"Your own figure, {override:g} h a week, only counts before the plan's first week is over: your finished "
            f"weeks set where it goes from here. {measured}"
        )
    if override is not None:
        return (
            f"The plan starts from your own figure, {override:g} h a week. {measured} "
            "Leave it empty to use the measured one."
        )
    if volume is not None and volume.before > monday_of(settings.plan_start):
        measured += f" The weeks from {volume.before:%b %-d} on start from it."
    return (
        f"{measured} Fitter than that? Set your own figure and the plan starts from it; "
        "leave it empty to use the measured one."
    )


def starting_note(settings: Settings, weeks: list) -> str | None:
    """The Season page's line on where the plan starts: "The plan starts from your recent training: 6.5 h a week over
    the last 6 weeks. Running builds by up to 10% a week and the whole week by up to 15%, reaching 12 h in week 7."
    None without synced history or the athlete's own figure."""
    volume, override = settings.starting_volume, settings.starting_hours_override
    if volume is None and override is None:
        return None
    finished = {f.start for f in settings.finished_weeks}
    open_from = volume.before if volume is not None else None
    first = next((w for w in weeks if w.start not in finished and (open_from is None or w.start >= open_from)), None)
    if first is None:
        return None
    ignored = override is not None and own_starting_hours(settings) is None
    if ignored:
        # Set once weeks were finished: the plan goes on from them (or from a figure measured after it started).
        override = None
        note = (
            f"Your own starting figure in Settings ({settings.starting_hours_override:g} h a week) only counts before "
            "the plan's first week is over: your finished weeks set where it goes from here."
        )
        if volume is None:
            start = starting_hours(settings, started_weeks(settings))
        else:
            note += f" Your synced training measured {volume.hours:g} h a week."
            start = volume.hours
    elif override is not None:
        note = f"The plan starts from the {override:g} h a week you set in Settings"
        note += f"; your synced training measured {volume.hours:g} h." if volume is not None else "."
        start = override
    else:
        assert volume is not None
        note = (
            f"The plan starts from your recent training: {volume.hours:g} h a week over the last {volume.weeks} weeks"
        )
        note += f", {volume.other_hours:g} h of it other cardio at a reduced weight." if volume.other_hours else "."
        start = volume.hours
    lo = settings.min_hours
    if first.phase is Phase.PREP and first.hours < min(round(start * 2) / 2, lo):
        # Prep eases in below the figure: say so, so no week seems to ignore it.
        note += f" Prep eases in at {first.hours:g} h in week {first.number}"
        note += f" and builds to {lo:g} h." if start >= lo else "."
    run = measured_running(settings)
    ramped = [w for w in weeks if w.run_hours is not None and not w.run_held]
    if start >= lo and run is not None and ramped:
        # Running ramps from the athlete's own running even when the week starts in the hours range.
        note += f" Running builds from your {hours_minutes(round(run * 60))} a week by up to"
        note += f" {round(RUN_RAMP_PER_WEEK * 100)}% a week"
        loading = [w for w in weeks if not (w.recovery or w.race_week or w.phase is Phase.TAPER)]
        caught = next((w for w in loading if w.index > ramped[-1].index), None)
        note += f", reaching its share of the week in week {caught.number}." if caught else "."
    if start < lo:
        note += " Running builds"
        if run is not None:
            note += f" from your {hours_minutes(round(run * 60))} a week"
        note += f" by up to {round(RUN_RAMP_PER_WEEK * 100)}% a week"
        note += f" and the whole week by up to {round(RAMP_PER_WEEK * 100)}%"
        # The ramp runs from the plan's first week through its finished weeks, unless the figure was measured after
        # the plan started: then it runs from the week it was measured for.
        fresh = override is None and volume is not None and volume.before > monday_of(settings.plan_start)
        since = next((w.index for w in weeks if w.start >= volume.before), 0) if fresh and volume else 0
        reach = next((w for w in weeks if w.index >= since and w.hours >= lo), None)
        if reach is not None:
            note += f", reaching {lo:g} h in week {reach.number}."
        else:
            top = max((w for w in weeks if w.index >= since), key=lambda w: w.hours)
            note += (
                f". At that rate the plan reaches {top.hours:g} h in week {top.number}: too few weeks before the"
                f" taper to reach {lo:g} h."
            )
    return note
