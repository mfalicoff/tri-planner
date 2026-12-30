"""Settings as an index and pages (docs/design/screens/navigation.html): the pages and their groups, where the old
one-page anchors go now, and the current value each index row shows. Pure, apart from what it is given.

The index answers most questions without opening anything: each row's value is a short line of what is set, and a
badge marks what needs attention ("New from tests", "Expires in 14 days", "Failing").

`PAGES` has the pages and their groups, each with the save section of the form it holds: a page posts only its own
section (`settings_form.settings_from_form`'s `sections`). `SERVICES` are the connections' own pages, `ANCHORS` where
the old one-page anchors go (``/settings`` redirects the old query links), `nav` the desktop side menu, `index_groups`
the index's rows and `connection_rows` the Connections rows. The templates are in `templates/settings/`.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..core.routine import DAY_FULL, facility_rows, routine_summary
from ..core.settings import AdaptationThresholds, AskRules, Penalties, Settings, WeatherThresholds
from ..core.zones import format_pace, run_pace_shown, run_pace_unit, swim_pace_text
from ..planning.races import format_goal, race_type


@dataclass(frozen=True)
class Page:
    """One Settings page: its URL slug, title, icon, the group it is in and the save section of the form it holds
    (`web.settings_form.SAVE_SECTIONS`; None for a page without the settings form)."""

    slug: str
    title: str
    icon: str
    group: str
    section: str | None
    lead: str
    # Your week's pages say that one week changes from the Week page.
    week_note: bool = False
    tile: str = ""  # the index tile's colour class ("s-race")
    index_title: str = ""  # the index row's name, when it isn't the title

    @property
    def row_title(self) -> str:
        return self.index_title or self.title

    @property
    def path(self) -> str:
        return f"/settings/{self.slug}"


GROUPS = (("plan", "Your plan"), ("week", "Your week"), ("connections", "Connections"), ("app", "You and the app"))

PAGES = {
    p.slug: p
    for p in (
        Page("race", "Race", "i-race", "plan", "race", "The race the plan counts back from.", tile="s-race"),
        Page(
            "hours",
            "Hours and sports",
            "i-clock",
            "plan",
            "training",
            "When training starts, how many hours a week, and how they split between the sports.",
        ),
        Page(
            "thresholds",
            "Thresholds and zones",
            "i-hard",
            "plan",
            "thresholds",
            "Your test results. Every target in the plan is a zone of these.",
        ),
        Page(
            "strength",
            "Strength",
            "i-strength",
            "plan",
            "strength",
            "Strength sessions a week and how they split.",
            tile="s-strength",
        ),
        Page(
            "routine",
            "Weekly routine",
            "i-week",
            "week",
            "routine",
            "When you're free to train in a usual week. The plan puts sessions inside these windows.",
            week_note=True,
        ),
        Page(
            "facilities",
            "Facilities and equipment",
            "i-pool",
            "week",
            "facilities",
            "Where you train and when it's open, and what you have at home.",
            week_note=True,
            tile="s-swim",
        ),
        Page(
            "activities",
            "Other activities",
            "i-other",
            "week",
            "other",
            "Sports and commitments the week is planned around. Hard ones count as hard days.",
            week_note=True,
            tile="s-other",
        ),
        Page(
            "connections",
            "Connections",
            "i-link",
            "connections",
            None,
            "All optional: the plan works without any of them. Each opens its own page with its key, its states and "
            "Disconnect.",
            index_title="Garmin, watch, calendar and imports",
        ),
        Page(
            "location",
            "Location and units",
            "i-pin",
            "app",
            "location",
            "Where you train, for the forecast and daylight, and the units the app shows.",
        ),
        Page(
            "app",
            "Rules, export, setup",
            "i-file",
            "app",
            "rules",
            "How the plan weighs its rules, your data, and starting again.",
        ),
    )
}

# The page of each save section, for the redirect after a save.
PAGE_OF_SECTION = {p.section: p for p in PAGES.values() if p.section}


@dataclass(frozen=True)
class Service:
    """One connection's own page under Settings → Connections."""

    slug: str
    title: str
    icon: str
    direction: str  # "in": data coming in; "out": the plan going out

    @property
    def path(self) -> str:
        return f"/settings/connections/{self.slug}"


SERVICES = {
    s.slug: s
    for s in (
        Service("garmin", "Garmin", "i-watch", "in"),
        Service("apple-health", "Apple Health", "i-heart", "in"),
        Service("macrofactor", "MacroFactor", "i-upload", "in"),
        Service("calendars", "Your calendars", "i-week", "in"),
        Service("weather", "Weather", "i-cloud", "in"),
        Service("watch", "Workouts on the watch", "i-send", "out"),
        Service("calendar", "Calendar", "i-week", "out"),
        Service("notifications", "Notifications", "i-bell", "out"),
        Service("agents", "Agents", "i-agent", "out"),
    )
}

# Where each anchor of the one-page Settings goes now (other pages, bookmarks and old links use them).
ANCHORS = {
    "race": "/settings/race",
    "training": "/settings/hours",
    "running": "/settings/hours#running",
    "split-advanced": "/settings/hours#split-advanced",
    "thresholds": "/settings/thresholds",
    "strength": "/settings/strength",
    "routine": "/settings/routine",
    "commute": "/settings/routine#commute",
    "facilities": "/settings/facilities",
    "other": "/settings/activities",
    "act-new": "/settings/activities#act-new",
    "location": "/settings/location",
    "body-more": "/settings/location#body-more",
    "sources": "/settings/connections",
    "garmin": "/settings/connections/garmin",
    "watch": "/settings/connections/watch",
    "health": "/settings/connections/apple-health",
    "macrofactor": "/settings/connections/macrofactor",
    "weather": "/settings/connections/weather",
    "calendar": "/settings/connections/calendar",
    "notifications": "/settings/connections/notifications",
    "sync": "/settings/connections#sync",
    "rules": "/settings/app#rules",
    "data": "/settings/app#data",
}


def nav(current: str | None) -> list[dict]:
    """The desktop side menu: Overview, then each group's pages, `current` marked."""
    items: list[dict] = [{"href": "/settings", "title": "Overview", "icon": "i-menu", "current": current is None}]
    for key, label in GROUPS:
        items.append({"group": label})
        items += [
            {"href": p.path, "title": p.title, "icon": p.icon, "current": p.slug == current}
            for p in PAGES.values()
            if p.group == key
        ]
    return items


# Index values


def _lower_first(text: str) -> str:
    """ "hockey practice", but "MTB ride" as typed."""
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def _list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def race_value(s: Settings) -> str:
    """ "Lakeshore 70.3 · June 13, 2027 · goal 5:45"."""
    parts = [s.race_name or race_type(s).label, f"{s.race_date:%B} {s.race_date.day}, {s.race_date.year}"]
    if s.goal_seconds:
        parts.append(f"goal {format_goal(s.goal_seconds, short=True)}")
    return " · ".join(parts)


def hours_value(s: Settings) -> str:
    """ "10–15 h a week · weaker: swim, bike"."""
    parts = [f"{s.min_hours:g}–{s.max_hours:g} h a week"]
    order = [sport for sport in ("swim", "bike", "run") if sport in s.weaker_sports]
    parts.append(f"weaker: {', '.join(order)}" if order else "no weaker sport")
    if s.run_limit is not None:
        parts.append("running limited")
    return " · ".join(parts)


def thresholds_value(s: Settings) -> str:
    """ "FTP 245 W · run 4:45 /km · CSS 1:52 /100 m", or what isn't set yet."""
    parts = []
    if s.ftp_w:
        parts.append(f"FTP {s.ftp_w} W")
    elif s.threshold_hr:
        parts.append(f"threshold heart rate {s.threshold_hr} bpm")
    if s.run_threshold_s_per_km:
        parts.append(f"run {format_pace(run_pace_shown(s, s.run_threshold_s_per_km))} {run_pace_unit(s)}")
    if s.swim_css_s_per_100m:
        parts.append(f"CSS {swim_pace_text(s, s.swim_css_s_per_100m)}")
    return " · ".join(parts) if parts else "Not set yet: the plan's test weeks measure them"


def strength_value(s: Settings, split_labels: dict) -> str:
    """ "2 a week · full body"."""
    if not s.strength_sessions:
        return "None"
    length = f" · {s.strength_minutes} min" if s.strength_minutes else ""
    return f"{s.strength_sessions} a week · {split_labels[s.strength_split].lower()}{length}"


def facilities_value(s: Settings) -> str:
    """ "Pool, gym, track · trainer and treadmill at home"."""
    places = [r["name"].lower() for r in facility_rows(s) if r["used"]]
    if s.has_open_water:
        places.append("open water")
    text = ", ".join(places) if places else "no pool, gym or track"
    home = [n for n, on in (("trainer", s.home_trainer), ("treadmill", s.home_treadmill)) if on]
    if home:
        text += f" · {_list(home)} at home"
    return text[0].upper() + text[1:]


def activities_value(s: Settings) -> str:
    """ "Hockey game Tue · hockey practice Thu"."""
    if not s.activities:
        return "None yet"
    parts = []
    for i, a in enumerate(s.activities):
        name = a.name if i == 0 else _lower_first(a.name)
        days = ", ".join(DAY_FULL[t.weekday][:3] for t in a.times)
        parts.append(f"{name} {days}" if days else name)
    return " · ".join(parts)


def location_value(s: Settings) -> str:
    """ "Springfield · km, °C, kg · America/Toronto"."""
    units = f"{'mi' if s.miles else 'km'}, °{s.temperature_unit.value.upper()}, {s.weight_unit}"
    return " · ".join([s.location.name if s.location else "No place set", units, s.timezone])


def rules_value(s: Settings) -> str:
    """ "Rules as suggested · export or delete your data · run setup again"."""
    suggested = (
        s.penalties == Penalties()
        and s.weather == WeatherThresholds()
        and s.adaptation == AdaptationThresholds()
        and s.ask == AskRules()
    )
    return f"{'Rules as suggested' if suggested else 'Your own rules'} · export or delete your data · run setup again"


# Connections


@dataclass(frozen=True)
class Badge:
    text: str
    kind: str  # "good", "warn", "bad", "key" or "outline"
    icon: str | None = None


def _expiry(days_left: int | None) -> str:
    return "Expires today" if days_left == 0 else f"Expires in {days_left} day{'s' if days_left != 1 else ''}"


def garmin_badge(src: dict) -> Badge | None:
    key, job = src["garmin_key"], src["garmin_job"]
    if not key:
        return None
    if job and job.failing:
        return Badge("Failing", "bad", "i-alert")
    if key.expired:
        return Badge("Key expired", "bad", "i-alert")
    if key.expiring:
        return Badge(_expiry(key.days_left), "warn", "i-alert")
    return Badge("Connected", "good", "i-check")


def _long_date(d) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def connection_rows(src: dict) -> dict[str, list[dict]]:
    """The Connections page's rows, by direction ("in", "out"): each service with its state in words and a badge.
    `src` is the Settings sources context (`sources_context` in `web/settings_routes.py`)."""
    rows: dict[str, list[dict]] = {"in": [], "out": []}
    key = src["garmin_key"]
    if key:
        garmin = f"Activities, HRV, sleep and more · key ends in {key.last4}"
        if key.expires_on:
            garmin += f" · {'expired' if key.expired else 'expires'} {_long_date(key.expires_on)}"
    else:
        garmin = "Activities, HRV, sleep and more · not connected"
    health = src["health"]
    if health.token:
        apple = (
            f"Through Health Auto Export · last data {src['health_last']}"
            if src["health_last"]
            else ("Through Health Auto Export · no data yet")
        )
    else:
        apple = "Through Health Auto Export · not set up"
    mf = src["macrofactor"].last
    macro = mf.text() if mf else "Upload its export: strength workouts, intake and weight"
    wj = src["weather_job"]
    if src["weather_place"]:
        weather = f"Open-Meteo for {src['weather_place']}"
        if wj and wj.last_ok_at:
            weather += f" · updated {wj.last_ok_at}"
    else:
        weather = "Open-Meteo · set your place in Location and units to get it"
    watch, wjob = src["watch"], src["watch_job"]
    sending = watch.how == "intervals" and watch.key_last4
    if sending:
        out = "Through intervals.icu" + (f" · {_lower_first(watch.last_send)}" if watch.last_send else "")
    else:
        out = "FIT files only: download a session's file from its page"
    cal = src["calendar"]
    values = {
        "garmin": (garmin, garmin_badge(src)),
        "apple-health": (apple, Badge("Receiving", "good", "i-check") if health.token and health.receiving else None),
        "macrofactor": (macro, None),
        "calendars": (calendars_value(src["calendars"]), calendars_badge(src["calendars"])),
        "weather": (weather, _job_badge(wj, "Working") if src["weather_place"] else None),
        "watch": (out, _job_badge(wjob, "Sending") if sending else None),
        "calendar": (
            f"A private link for Apple Calendar · {'on' if cal.on else 'off'}",
            Badge("On", "good", "i-check") if cal.on else Badge("Off", "outline"),
        ),
        "notifications": notifications_row(src["notify"]),
        "agents": (
            "Let an agent such as Claude Code read your training and help change the plan",
            Badge("On", "good", "i-check") if src["agents"].on else Badge("Off", "outline"),
        ),
    }
    for slug, service in SERVICES.items():
        value, badge = values[slug]
        rows[service.direction].append({"service": service, "value": value, "badge": badge})
    return rows


def notifications_row(n: dict) -> tuple[str, Badge]:
    """ "Through ntfy · moved sessions and low readiness", or what they are."""
    if not n["on"]:
        return "A message when the app moves a session, readiness is low or a sync fails", Badge("Off", "outline")
    kinds = [k["short"] for k in n["kinds"] if k["checked"]]
    value = f"Through ntfy · {_list(kinds) if kinds else 'nothing picked'}"
    return value, Badge("Failing", "bad", "i-alert") if n["error"] else Badge("On", "good", "i-check")


def calendars_value(cs: dict) -> str:
    """ "Work and Hockey · planned around", or what adding one does."""
    if not cs["list"]:
        return "Plan around work, matches and evenings out · none added"
    names = [c["name"] for c in cs["list"]]
    return f"{_list(names if len(names) < 4 else [*names[:2], f'{len(names) - 2} more'])} · planned around"


def calendars_badge(cs: dict) -> Badge | None:
    if not cs["list"]:
        return None
    if any(c["error"] for c in cs["list"]):
        return Badge("Failing", "bad", "i-alert")
    return Badge("Connected", "good", "i-check")


def _job_badge(job, working: str) -> Badge | None:
    if job and job.failing:
        return Badge("Failing", "bad", "i-alert")
    if job and job.last:
        return Badge(working, "good", "i-check")
    return None


def connections_value(src: dict) -> tuple[str, Badge | None]:
    """The index's Connections row: "Garmin connected · workouts on the watch · calendar off · synced 7:00", and a
    badge when something needs attention (or "Working" when everything connected works)."""
    key, gjob = src["garmin_key"], src["garmin_job"]
    if key:
        parts = ["Garmin key expired" if key.expired else "Garmin connected"]
    else:
        parts = ["Garmin not connected"]
    watch = src["watch"]
    parts.append("workouts on the watch" if watch.how == "intervals" and watch.key_last4 else "FIT files only")
    parts.append(f"calendar {'on' if src['calendar'].on else 'off'}")
    if key and gjob and gjob.last_ok_at:
        parts.append(f"synced {gjob.last_ok_at}")
    failing = [r for r in src["job_rows"] if r.failing and not r.stopped]
    if failing:
        return " · ".join(parts), Badge("Failing", "bad", "i-alert")
    badge = garmin_badge(src)
    if badge and badge.kind != "good":
        return " · ".join(parts), badge
    return " · ".join(parts), Badge("Working", "good", "i-check") if key else None


def index_groups(s: Settings, src: dict, split_labels: dict, new_tests: bool) -> list[dict]:
    """The index: each group with its rows (the page, its current value and a badge)."""
    connections, connections_badge = connections_value(src)
    values = {
        "race": (race_value(s), None),
        "hours": (hours_value(s), None),
        "thresholds": (thresholds_value(s), Badge("New from tests", "key") if new_tests else None),
        "strength": (strength_value(s, split_labels), None),
        "routine": (routine_summary(s), None),
        "facilities": (facilities_value(s), None),
        "activities": (activities_value(s), None),
        "connections": (connections, connections_badge),
        "location": (location_value(s), None),
        "app": (rules_value(s), None),
    }
    groups = []
    for key, label in GROUPS:
        rows = []
        for page in PAGES.values():
            if page.group != key:
                continue
            value, badge = values[page.slug]
            rows.append({"page": page, "value": value, "badge": badge})
        groups.append({"key": key, "label": label, "rows": rows})
    return groups
