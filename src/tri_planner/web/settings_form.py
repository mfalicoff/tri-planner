"""The Settings form read into `Settings`, section by section, and the labels of its fields."""

from __future__ import annotations

import re
from datetime import date
from zoneinfo import available_timezones

from pydantic import ValidationError

from ..core.pool import Pool
from ..core.routine import (
    commute_from_form,
    facilities_from_form,
    home_hours_from_form,
    routine_from_form,
    travel_from_form,
)
from ..core.settings import (
    ASK_RULES,
    PLACE_USE_LABELS,
    ActivityIntensity,
    ActivityTime,
    AdaptationThresholds,
    AskRules,
    DistanceUnit,
    FieldError,
    LegCourse,
    Location,
    OpenWater,
    OtherActivity,
    Penalties,
    PlaceUse,
    RaceCourse,
    RunLimit,
    SavedPlace,
    Settings,
    StrengthSplit,
    TemperatureUnit,
    WeatherThresholds,
    WeekStart,
    outdoor_months_for,
)
from ..planning.course import climb_m
from ..planning.plan import (
    check_length,
    next_monday,
)
from ..planning.races import (
    CUSTOM,
    SPLIT_LABELS,
    TRIATHLON_SPORTS,
    SplitGroup,
    parse_goal,
    race_type,
)
from ..sources.geocoding import Geocoder, GeocodingError, open_meteo_geocode
from ..sources.gpx import MAX_BYTES, GpxRejected, leg_from_gpx
from ..training import (
    nutrition,
)
from .form_fields import ReadForm, Rejected, read_clock, read_date, read_number, read_whole
from .thresholds_form import thresholds_from_form
from .tune_up_view import tune_ups_from_form
from .units import (
    WEATHER_LABELS,
    _weather_converters,
    course_measures,
    kg_of,
    leg_shown,
    leg_stored,
    open_water_measures,
    weather_display,
)
from .words import error_message

# "When the plan adapts" (`adaptation.py`): each threshold and its label.
ADAPT_LABELS = {
    "yellow_days": "Yellow readiness days in a row that make today's hard session easy",
    "form_floor": "Form under which next week's hours are cut",
    "fatigue_cut_percent": "How much they are cut (%)",
    "ramp_per_week": "Fitness rise in 7 days that holds next week's hours",
    "low_balance_kcal": "Kcal under expenditure that counts as a low day",
    "low_days": "Low days of the last 7 that hold next week's hours and raise carbohydrate",
    "fast_loss_percent": "Weight loss a week that warns (%)",
    "fast_loss_weeks": "Weeks of that loss in a row",
}


def adaptation_from_form(current: Settings, form) -> AdaptationThresholds:
    """The "When the plan adapts" section. A form without it keeps the current thresholds."""
    values = current.adaptation.model_dump()
    for key in ADAPT_LABELS:
        raw = (form.get(f"ad_{key}") or "").strip()
        if raw:
            values[key] = read_number(form, f"ad_{key}")
    return AdaptationThresholds.model_validate(
        {k: int(v) if isinstance(getattr(current.adaptation, k), int) else v for k, v in values.items()}
    )


PENALTY_LABELS = {
    "key_after_game": "Key session the day after a hard other activity",
    "hard_back_to_back": "Hard days back to back",
    "strength_on_easy_day": "Strength on an easy day",
    "long_on_weekday": "Long session on a weekday",
    "third_session": "Third session in a day",
    "indoor": "Session moved indoors",
    "long_run_indoor": "Long run moved indoors",
    "moved": "Session moved from the last plan",
    "hard_with_long": "Hard session on the same day as a long one",
    "shortened": "Long session shortened to 80%",
    "commute_bonus": "Session on a commute (taken off: it frees a window)",
    "test_not_fresh": "Threshold test on tired legs (after leg strength, a long session or a hard activity)",
    "test_day_full": "Threshold test on a full day (two other sessions or activities)",
    "key_after_strength": "Key session after leg strength the same day",
    "outdoors_after_dark": "Outdoor session before sunrise or after sunset",
    "long_late": "Long session starting at noon or later",
    "long_after_strength": "Long session after upper-body strength the same day",
    "tired_legs": "Long session or bike or run test after leg strength or a leg-loading activity",
    "hard_on_activity_day": "Hard session (or the race rehearsal) on the day of a hard other activity",
}


def weather_from_form(current: Settings, form) -> WeatherThresholds:
    """The Weather section, read in the units it was shown in. An unchanged field keeps its exact stored value."""
    values = {}
    for key in WEATHER_LABELS:
        name = f"wx_{key}"
        if name not in form or form[name].strip() == weather_display(current, key):
            values[key] = getattr(current.weather, key)
        else:
            _, to_metric = _weather_converters(current, key)
            values[key] = to_metric(read_number(form, name))
    return WeatherThresholds(**values)


def open_water_from_form(current: Settings, form) -> OpenWater:
    """The Open water card's season and limits (``ow_shown`` marks that it was there). An emptied limit goes back to
    its default, and the hemisphere's own months stay unset, so they follow a new place."""
    if "ow_shown" not in form:
        return current.open_water
    months = (read_whole(form, "ow_from"), read_whole(form, "ow_to"))
    limits = {}
    for key, measure in open_water_measures(current).items():
        value = measure.read(form, f"ow_{key}", getattr(current.open_water, key))
        if value is not None:
            limits[key] = value
    kept = current.open_water.months if months == current.open_water_months else months
    return OpenWater(months=kept, **limits)


def timezone_choices(current: str) -> list[str]:
    """Every IANA zone name the server knows, with the current one included."""
    return sorted(available_timezones() | {current, "UTC"})


def location_from_form(current: Settings, form, geocode: Geocoder) -> dict:
    """The Location and units section. A new place name is looked up once, and sets the time zone unless the
    athlete also picked one. Missing fields keep their current values."""
    update: dict = {}
    timezone = (form.get("timezone") or current.timezone).strip()
    if "place" in form:
        place = form["place"].strip()
        if not place:
            update["location"] = None
        elif current.location is None or place != current.location.name:
            try:
                found = geocode(place)
            except GeocodingError as e:
                raise FieldError(error_message(e), "place") from e
            update["location"] = Location(name=place, latitude=found.latitude, longitude=found.longitude)
            if timezone == current.timezone and found.timezone in available_timezones():
                timezone = found.timezone
            if current.outdoor_ride_months == outdoor_months_for(current.location):
                # Months the athlete never changed follow the new place's hemisphere.
                update["outdoor_ride_months"] = outdoor_months_for(update["location"])
    update["timezone"] = timezone
    if "easy_runs_after_dark_shown" in form:
        update["easy_runs_after_dark"] = "easy_runs_after_dark" in form
    if "route_streets_shown" in form:
        update["route_streets"] = "route_streets" in form
    for name, kind in (
        ("distance_unit", DistanceUnit),
        ("temperature_unit", TemperatureUnit),
        ("week_start", WeekStart),
    ):
        if form.get(name):
            update[name] = kind(form[name])
    if "body_weight" in form:
        weight = form["body_weight"].strip()
        # Typed in the unit the page showed (pounds with miles), stored in kilograms.
        shown = read_number(form, "body_weight") if weight else None
        update["body_weight_kg"] = kg_of(current, shown, current.body_weight_kg)
    return update


STRENGTH_LABELS = {
    StrengthSplit.FULL_BODY: "Full body",
    StrengthSplit.UPPER_LOWER: "Upper / lower",
    StrengthSplit.PUSH_PULL_LEGS: "Push / pull / legs",
}


def weaker_from_form(form) -> list[str]:
    """The Weaker sports chips: any of swim, bike and run, or None."""
    if hasattr(form, "getlist"):
        chosen = form.getlist("weaker")
    else:  # a plain dict
        value = form.get("weaker", [])
        chosen = [value] if isinstance(value, str) else list(value)
    if "none" in chosen:
        return []
    return [sport.value for sport in TRIATHLON_SPORTS if sport.value in chosen]


def splits_from_form(current: Settings, draft: Settings, form) -> dict:
    """The Advanced split by phase, for `draft` (the new distance and weaker sports).

    A row left as the page showed it, or showing the new suggestion (the page updates it when
    the weaker sports change), follows the suggestion, or stays the athlete's own if it was. Any
    other row becomes the athlete's own. Reset to suggested clears them all.
    """
    if "split_reset" in form:
        return {f"split_{group.value}": None for group in SplitGroup}
    race = race_type(draft)
    if race.sports != TRIATHLON_SPORTS or f"split_{SplitGroup.BASE.value}_swim" not in form:
        return {}
    shown = race_type(current).sport_split(current)
    suggested = race.suggested_split(race.weaker(draft))
    update = {}
    for group in SplitGroup:
        names = [f"split_{group.value}_{sport.value}" for sport in TRIATHLON_SPORTS]
        values = []
        for name in names:
            try:
                values.append(int(form[name]))
            except (KeyError, ValueError) as e:
                raise FieldError("Write each sport's share as a whole percent.", name) from e
        values = tuple(values)
        if min(values) < 0 or sum(values) != 100:
            raise FieldError(f"The {SPLIT_LABELS[group]} split must add up to 100%.", names[0])
        if values == suggested[group] and values != shown[group]:
            update[f"split_{group.value}"] = None
        elif values != shown[group]:
            update[f"split_{group.value}"] = tuple(v / 100 for v in values)
    return update


def rule_values(s: Settings) -> dict[str, str]:
    """What each Rules row says while closed (Settings → Rules, export, setup)."""
    asks = sum(1 for key in ASK_RULES if getattr(s.ask, key))
    penalties = "As suggested" if s.penalties == Penalties() else "Your own"
    chill, heat = (f"{float(weather_display(s, key)):g}".replace("-", "−") for key in ("wind_chill_c", "heat_feels_c"))
    degrees = "°F" if s.temperature_unit is TemperatureUnit.FAHRENHEIT else "°C"
    return {
        "ask": f"Ask me for {asks} of {len(ASK_RULES)} · dropping a session always asks",
        "penalties": f"{penalties} · {len(PENALTY_LABELS)} rules",
        "weather": f"Rain from {s.weather.rain_probability}%, wind chill below {chill} {degrees}, "
        f"feels like over {heat} {degrees}",
    }


def settings_with_dates(current: Settings, form, today: date) -> Settings:
    """`current` with the form's distance, race date and training start (empty: the next Monday). A form without a
    field keeps its current value."""
    kind = form.get("race_type") or current.race_type
    custom_legs = dict(current.custom_legs_km)
    if kind == CUSTOM:
        # Typed in the unit the page showed (miles or km), stored in km.
        custom_legs = {
            leg: leg_stored(current, leg, read_number(form, f"custom_{leg}_km", leg_shown(current, leg), "a distance"))
            for leg in ("swim", "bike", "run")
        }
        for leg, km in custom_legs.items():
            if km <= 0:
                raise FieldError(
                    f"The {leg} distance must be more than 0 {current.distance_unit_word()}.", f"custom_{leg}_km"
                )
    draft = current.model_copy(
        update={
            "race_type": kind,
            "custom_legs_km": custom_legs,
            "race_date": read_date(form, "race_date") or current.race_date,
            "plan_start": (read_date(form, "plan_start") or next_monday(today))
            if "plan_start" in form
            else current.plan_start,
        }
    )
    draft = Settings.model_validate(draft.model_dump())
    if draft.race_date <= draft.plan_start:
        raise FieldError("The race must be after the training start.", "race_date")
    return draft


def leg_course_from_form(
    form, sport: str, km: float, was: LegCourse | None, was_km: float, measure
) -> LegCourse | None:
    """One leg's hills: a GPX file chosen now, else the climbing typed. A figure left as the page showed it keeps the
    file it came from."""
    field = f"course_{sport}_climb"
    upload = form.get(f"course_{sport}_gpx")
    if getattr(upload, "filename", None):
        try:
            return leg_from_gpx(upload.file.read(MAX_BYTES + 1), km, sport)
        except GpxRejected as e:
            raise FieldError(str(e), field) from e
    kept = climb_m(was, was_km) if was else None
    climb = measure.read(form, field, kept)
    if climb is None:
        return None
    return was if climb == kept else LegCourse(climb_m=climb)


def course_from_form(current: Settings, draft: Settings, form, geocode: Geocoder) -> RaceCourse | None:
    """Course and weather (Settings → Race), for ``draft``'s race distance; None when all of it is empty. A form
    without it keeps the current course."""
    if "course_shown" not in form:
        return current.course
    was, measures = current.course or RaceCourse(), course_measures(current)
    legs = {}
    for sport, leg in (("bike", was.bike), ("run", was.run)):
        km, was_km = (next((x.km for x in race_type(s).legs if x.sport == sport), 0.0) for s in (draft, current))
        legs[sport] = leg_course_from_form(form, sport, km, leg, was_km, measures[f"{sport}_climb"])
    name = str(form.get("course_place") or "").strip()
    place = was.place if was.place and name == was.place.name else None
    if name and place is None:
        if len(name) > 120:
            raise FieldError("Keep the place to 120 characters.", "course_place")
        try:
            found = geocode(name)
        except GeocodingError as e:
            raise FieldError(error_message(e), "course_place") from e
        place = Location(name=name, latitude=found.latitude, longitude=found.longitude)
    course = RaceCourse(
        **legs,
        place=place,
        temperature_c=measures["temperature"].read(form, "course_temperature", was.temperature_c),
        humidity_percent=measures["humidity"].read(form, "course_humidity", was.humidity_percent),
        wind_kmh=measures["wind"].read(form, "course_wind", was.wind_kmh),
    )
    return None if course == RaceCourse() else course


SWEAT_WEIGHTS = ("sweat_before", "sweat_after")


def in_kg(current: Settings, form) -> dict:
    """The body fat and sweat test fields for `nutrition.settings_from_form`, the sweat test's weights in kg (typed in
    pounds with miles)."""
    names = ("body_fat", "sweat_before", "sweat_after", "sweat_drunk", "sweat_minutes")
    out = {n: str(form.get(n) or "") for n in names if n in form}
    test = current.sweat_test
    for n, kept in zip(SWEAT_WEIGHTS, (test.before_kg, test.after_kg) if test else (None, None), strict=True):
        if current.miles and out.get(n, "").strip():
            try:
                out[n] = f"{kg_of(current, float(out[n].replace(',', '.')), kept):g}"
            except ValueError:
                pass  # refused there, with its field
    return out


# The Settings sections with a Save, by id, and the name each Save button carries ("Save Race").
SAVE_SECTIONS = {
    "race": "Race",
    "training": "Hours and sports",
    "thresholds": "Thresholds and zones",
    "strength": "Strength",
    "routine": "Weekly routine",
    "facilities": "Facilities and equipment",
    "location": "Location and units",
    "rules": "Rules",
}

# The section of the Settings page and the form field of each setting, for an error about a whole setting.
SETTING_SECTIONS = {
    "race": ("race_name", "race_type", "race_date", "custom_legs_km", "goal_seconds", "course", "tune_ups"),
    "training": ("plan_start", "min_hours", "max_hours", "starting_hours_override", "weaker_sports", "run_limit"),
    "thresholds": ("ftp_w", "threshold_hr", "run_threshold_s_per_km", "swim_css_s_per_100m"),
    "strength": ("strength_sessions", "strength_split", "strength_minutes", "strength_fixed"),
    "routine": ("routine", "commute", "max_sessions_per_day", "changeover_minutes"),
    "facilities": (
        "facilities",
        "home_trainer",
        "home_treadmill",
        "gym_bikes",
        "gym_treadmills",
        "pool",
        "home_hours",
        "outdoor_ride_months",
        "travel_minutes",
        "same_building",
        "saved_places",
        "open_water",
    ),
    "other": ("activities",),
    "location": (
        "location",
        "timezone",
        "easy_runs_after_dark",
        "route_streets",
        "distance_unit",
        "temperature_unit",
        "week_start",
        "body_weight_kg",
    ),
    "rules": ("penalties", "weather", "adaptation", "ask", "show_planner_details"),
}
SETTING_FIELDS = {
    "goal_seconds": "goal_time",
    "ftp_w": "ftp",
    "run_threshold_s_per_km": "run_pace",
    "swim_css_s_per_100m": "css",
    "location": "place",
    "body_weight_kg": "body_weight",
    "body_fat_percent": "body_fat",
    "outdoor_ride_months": "outdoor_from",
}


def settings_from_form(
    current: Settings,
    form,
    geocode: Geocoder = open_meteo_geocode,
    today: date | None = None,
    sections: set[str] | None = None,
) -> Settings:
    """The settings as submitted. A form that can't be saved raises `Rejected`, naming the section of the page
    and, when it can tell, the field. With `sections` (a page's, `settings_view.Page.section`), only those sections
    are read and the rest stay as they are."""
    today = today or date.today()
    form = ReadForm(form)

    def read(section: str) -> bool:
        return sections is None or section in sections

    race: dict = {}
    kind, custom_legs = current.race_type, current.custom_legs_km
    if read("race") or read("training"):
        with form.section("race" if read("race") else "training"):
            dated = settings_with_dates(current, form, today)
            kind, custom_legs = dated.race_type, dated.custom_legs_km
            race = {"race_type": kind, "custom_legs_km": custom_legs, "race_date": dated.race_date}
            if read("training"):
                race["plan_start"] = dated.plan_start
            if read("race"):
                race["race_name"] = str(form.get("race_name") or "").strip() or current.race_name
    if read("race"):
        with form.section("race", field="goal_time"):
            race["goal_seconds"] = parse_goal(form.get("goal_time", ""))
        with form.section("race"):
            race["course"] = course_from_form(current, dated, form, geocode)
            race["tune_ups"] = tune_ups_from_form(current, dated, form, today)

    training: dict = {}
    if read("training") or kind != current.race_type:
        with form.section("training"):
            if read("training"):
                min_hours = read_number(form, "min_hours", setting="Settings.min_hours")
                max_hours = read_number(form, "max_hours", setting="Settings.max_hours")
            else:
                min_hours, max_hours = current.min_hours, current.max_hours
            if kind != current.race_type:
                # Hours the athlete left at the old distance's suggestion follow the new distance.
                old = race_type(current).hours
                if (min_hours, max_hours) == old:
                    draft = current.model_copy(update={"race_type": kind, "custom_legs_km": custom_legs})
                    min_hours, max_hours = race_type(Settings.model_validate(draft.model_dump())).hours
            training = {"min_hours": min_hours, "max_hours": max_hours}
            if read("training"):
                training.update(
                    {
                        "starting_hours_override": starting_override_from_form(current, form),
                        "weaker_sports": weaker_from_form(form) if "weaker_shown" in form else current.weaker_sports,
                        "run_limit": run_limit_from_form(current, form, today),
                    }
                )

    thresholds: dict = {}
    if read("thresholds"):
        with form.section("thresholds"):
            thresholds = thresholds_from_form(current, form, today)

    strength: dict = {}
    if read("strength"):
        with form.section("strength"):
            strength = {
                "strength_sessions": read_whole(
                    form, "strength_sessions", current.strength_sessions, "Settings.strength_sessions"
                ),
                "strength_split": StrengthSplit(form.get("strength_split") or current.strength_split),
                "strength_minutes": strength_minutes_from_form(current, form),
                "strength_fixed": "strength_fixed" in form
                if "strength_fixed_shown" in form
                else current.strength_fixed,
            }

    routine: dict = {}
    if read("routine"):
        with form.section("routine"):
            routine = {
                "routine": routine_from_form(current.routine, form) or current.routine,
                "commute": commute_from_form(current, form),
                "max_sessions_per_day": read_whole(
                    form, "max_sessions_per_day", current.max_sessions_per_day, "Settings.max_sessions_per_day"
                ),
                "changeover_minutes": read_whole(
                    form, "changeover_minutes", current.changeover_minutes, "Settings.changeover_minutes"
                ),
            }

    facilities: dict = {}
    if read("facilities"):
        with form.section("facilities"):
            facilities = {
                "outdoor_ride_months": (read_whole(form, "outdoor_from"), read_whole(form, "outdoor_to")),
                **equipment_from_form(current, form),
                "pool": pool_from_form(current, form),
                "facilities": facilities_from_form(current, form),
                "home_hours": home_hours_from_form(current, form),
                **travel_from_form(current, form),
                "saved_places": places_from_form(current, form),
                "open_water": open_water_from_form(current, form),
            }

    activities: dict = {}
    if read("other"):
        with form.section("other", loc=lambda loc: _activity_field(form, loc)):
            activities = {"activities": activities_from_form(current, form)}

    location: dict = {}
    if read("location"):
        with form.section("location"):
            location = {
                **location_from_form(current, form, geocode),
                **nutrition.settings_from_form(in_kg(current, form)),
            }
        if facilities and facilities["outdoor_ride_months"] != current.outdoor_ride_months:
            location.pop("outdoor_ride_months", None)  # changed by hand in this save: the athlete's months stay

    rules: dict = {}
    if read("rules"):
        if "rules_reset" in form:  # Rules' Reset to defaults: the penalties, weather limits and adaptation thresholds
            rules = {
                "penalties": Penalties(),
                "weather": WeatherThresholds(),
                "adaptation": AdaptationThresholds(),
                "ask": AskRules(),
            }
        else:
            with form.section("rules", loc=lambda loc: f"pen_{loc[0]}"):
                penalties = Penalties(
                    **{
                        # A form without the field keeps it; an emptied one is refused.
                        k: read_whole(form, f"pen_{k}", None if f"pen_{k}" in form else getattr(current.penalties, k))
                        for k in PENALTY_LABELS
                    }
                )
            with form.section("rules", loc=lambda loc: f"wx_{loc[0]}"):
                weather = weather_from_form(current, form)
            with form.section("rules", loc=lambda loc: f"ad_{loc[0]}"):
                adapt = adaptation_from_form(current, form)
            rules = {"penalties": penalties, "weather": weather, "adaptation": adapt}
            if "ask_shown" in form:
                # Your call: each rule Ask me or Automatic (`settings.AskRules`).
                rules["ask"] = AskRules(**{r: form.get(f"ask_{r}") == "ask" for r in ASK_RULES})
        if "show_planner_details_shown" in form:
            rules["show_planner_details"] = "show_planner_details" in form

    settings = current.model_copy(
        update={
            **race,
            **training,
            **strength,
            **routine,
            **facilities,
            **activities,
            **rules,
            **location,
            **thresholds,
        }
    )
    # Re-validate the whole model, since model_copy does not.
    try:
        settings = Settings.model_validate(settings.model_dump())
    except ValidationError as e:
        loc = e.errors()[0]["loc"] if e.errors() else ()
        name = str(loc[0]) if loc else ""
        section = next((k for k, names in SETTING_SECTIONS.items() if name in names), None)
        if name in ("penalties", "weather", "adaptation") and len(loc) > 1:
            field = f"{dict(penalties='pen', weather='wx', adaptation='ad')[name]}_{loc[1]}"
        else:
            field = SETTING_FIELDS.get(name, name if name in form else None)
        raise Rejected(error_message(e), section, field) from e
    with form.section("training"):
        settings = settings.model_copy(update=splits_from_form(current, settings, form))
    if settings.min_hours > settings.max_hours:
        raise Rejected("Minimum hours must not be above maximum hours.", "training", "min_hours")
    with form.section("training", field="plan_start"):
        check_length(settings)
    return settings


def _activity_field(form: ReadForm, loc: tuple) -> str | None:
    """The field of the activity being read when its check failed (``act_0_name``, ``act_new_minutes``)."""
    prefix = next((m.group(1) for n in reversed(form.read) if (m := re.match(r"(act_(?:\d+|new))_", n))), None)
    return f"{prefix}_{loc[0]}" if prefix and loc[0] in ("name", "intensity", "minutes") else None


def starting_override_from_form(current: Settings, form) -> float | None:
    """The athlete's own starting figure: empty uses the measured one. A form without the field keeps it."""
    if "starting_hours_override" not in form:
        return current.starting_hours_override
    value = form["starting_hours_override"].strip()
    return read_number(form, "starting_hours_override", setting="Settings.starting_hours_override") if value else None


# The Running fields (Hours and sports, setup step 3): Normal or Limited, the longest run now and the run-walk.
RUN_LIMIT_FIELDS = {"longest_minutes": "run_longest", "run_minutes": "run_run", "walk_minutes": "run_walk"}


def run_limit_from_form(current: Settings, form, today: date) -> RunLimit | None:
    """Running limited after an injury, as submitted (``run_limited`` 1 or 0), or None. A form without the Running
    field keeps the current limit. The longest run grows from the day it was set (`RunLimit.since`): today when the
    limit is new or its longest run changed, else when it was set."""
    if "run_limited" not in form:
        return current.run_limit
    if str(form.get("run_limited")) != "1":
        return None
    was = current.run_limit
    values = {}
    for key, name in RUN_LIMIT_FIELDS.items():
        default = getattr(was, key) if was else RunLimit.model_fields[key].default
        values[key] = read_whole(form, name, default, f"RunLimit.{key}")
    since = was.since if was and was.longest_minutes == values["longest_minutes"] else today
    try:
        return RunLimit(**values, since=since)
    except ValidationError as e:
        loc = e.errors()[0]["loc"] if e.errors() else ()
        raise FieldError(error_message(e), RUN_LIMIT_FIELDS.get(str(loc[0]) if loc else "", "run_longest")) from e


def strength_minutes_from_form(current: Settings, form) -> int | None:
    """The usual strength length: empty follows the phase. A form without the field keeps it."""
    if "strength_minutes" not in form:
        return current.strength_minutes
    if not str(form["strength_minutes"]).strip():
        return None
    return read_whole(form, "strength_minutes", setting="Settings.strength_minutes")


def places_from_form(current: Settings, form) -> list[SavedPlace]:
    """The saved places (``saved_0_name``…), then a new one if named (``saved_new_name``). A form without them keeps
    the current ones. Each use has one usual place."""
    if "saved_shown" not in form:
        return current.saved_places
    found: list[SavedPlace] = []
    usual: dict[PlaceUse, str] = {}
    rows = []
    while f"saved_{len(rows)}_id" in form:
        rows.append(f"saved_{len(rows)}")
    for prefix in [*rows, "saved_new"]:
        name = str(form.get(f"{prefix}_name") or "").strip()
        address = str(form.get(f"{prefix}_address") or "").strip()
        if f"{prefix}_delete" in form:
            continue
        if not name:
            if prefix == "saved_new" and not address:
                continue
            raise FieldError("Give the place a name.", f"{prefix}_name")
        for value, most, field in ((name, 60, "name"), (address, 200, "address")):
            if len(value) > most:
                raise FieldError(f"Keep the {field} to {most} characters.", f"{prefix}_{field}")
        picked = form.getlist(f"{prefix}_use") if hasattr(form, "getlist") else form.get(f"{prefix}_use", [])
        uses = [u for u in PlaceUse if u.value in ([picked] if isinstance(picked, str) else picked)]
        for u in uses:
            if u in usual:
                raise FieldError(
                    f"{usual[u]} is already the usual place for {PLACE_USE_LABELS[u].lower()}. Pick one of the two.",
                    f"{prefix}_name",
                )
            usual[u] = name
        kept = {"id": str(form[f"{prefix}_id"])} if prefix != "saved_new" else {}
        found.append(SavedPlace(name=name, address=address, usual_for=uses, **kept))
    return found


def equipment_from_form(current: Settings, form) -> dict:
    """The "At home" switches and what the gym has ("At the gym"). A form without them keeps the current equipment."""
    out = {"home_trainer": current.home_trainer, "home_treadmill": current.home_treadmill}
    if "equipment" in form:
        out = {"home_trainer": "home_trainer" in form, "home_treadmill": "home_treadmill" in form}
    if "gym_kit" in form:
        return {**out, "gym_bikes": "gym_bikes" in form, "gym_treadmills": "gym_treadmills" in form}
    return {**out, "gym_bikes": current.gym_bikes, "gym_treadmills": current.gym_treadmills}


def pool_from_form(current: Settings, form) -> Pool:
    """The pool's length and its unit. A form without them (a place's hours being edited) keeps the pool."""
    if "pool_length" not in form:
        return current.pool
    length = read_number(form, "pool_length", what="a pool length")
    try:
        return Pool(length=length, unit=form.get("pool_unit") or current.pool.unit)
    except ValidationError as e:
        raise FieldError("A pool is 10 to 100 metres or yards long.", "pool_length") from e


def activities_from_form(current: Settings, form) -> list[OtherActivity]:
    """The Other activities section: each activity with its usual times, then a new one if named."""

    def times(prefix: str) -> list[ActivityTime]:
        result = []
        j = 0
        while f"{prefix}_time_{j}_weekday" in form:
            if f"{prefix}_time_{j}_remove" not in form:
                start = read_clock(form, f"{prefix}_time_{j}_start")
                result.append(ActivityTime(weekday=int(form[f"{prefix}_time_{j}_weekday"]), start=start))
            j += 1
        if form.get(f"{prefix}_newtime_weekday"):
            start = read_clock(form, f"{prefix}_newtime_start")
            result.append(ActivityTime(weekday=int(form[f"{prefix}_newtime_weekday"]), start=start))
        return result

    activities = []
    i = 0
    while f"act_{i}_id" in form:
        prefix = f"act_{i}"
        if f"{prefix}_delete" not in form:
            activities.append(
                OtherActivity(
                    id=form[f"{prefix}_id"],
                    name=form[f"{prefix}_name"],
                    intensity=ActivityIntensity(form[f"{prefix}_intensity"]),
                    legs=f"{prefix}_legs" in form,
                    sport=_sport(current, form, prefix),
                    minutes=read_whole(form, f"{prefix}_minutes", setting="OtherActivity.minutes"),
                    times=times(prefix),
                )
            )
        i += 1
    if (form.get("act_new_name") or "").strip():
        activities.append(
            OtherActivity(
                name=form["act_new_name"],
                intensity=ActivityIntensity(form.get("act_new_intensity") or "moderate"),
                legs="act_new_legs" in form,
                sport=form.get("act_new_sport") or None,
                minutes=read_whole(form, "act_new_minutes", 60, "OtherActivity.minutes"),
                times=times("act_new"),
            )
        )
    return activities


def _sport(current: Settings, form, prefix: str) -> str | None:
    """What an activity counts as: the form's choice, or what it counted as before when the form has no such field."""
    if f"{prefix}_sport" in form:
        return form.get(f"{prefix}_sport") or None
    before = current.activity(str(form.get(f"{prefix}_id")))
    return before.sport.value if before is not None and before.sport is not None else None
