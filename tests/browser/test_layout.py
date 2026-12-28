"""No page is wider than its screen, in every engine: at 390 px, on a small phone at 360 px and at 320 px (200% zoom),
and on a desktop. The header, the tabs and the Week page's sheets are on screen and can be pressed.

Every page the app serves as a screen (``docs/design/parity.json``'s ``pages``) is opened with the default settings
(a pool open twice on weekdays, two other activities), and in the states that widened pages before: a facility being
edited, the setup's Add an activity form open, a rejected step 4. The page's own width (``scrollWidth``) is measured,
not ``window.innerWidth``, which a phone browser widens to the content. A whole-page capture of each page is kept when
captures are asked for (``conftest.py``). The Design parity check compares Chromium's pages with their designs.
"""

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest
from conftest import MONDAY, PHONE_WIDTH
from fitfile import fit_file
from pages import pressable, too_wide

from tri_planner.core.settings import DistanceUnit
from tri_planner.planning.activity import Activity
from tri_planner.training import aerobic
from tri_planner.training.patterns import Factor, KeySession
from tri_planner.web import patterns_page, settings_view

# The widths measured: the designs' phone, a small Android phone, and a phone (or laptop) at 200% zoom.
WIDTHS = (PHONE_WIDTH, 360, 320)
PARITY = Path(__file__).parents[2] / "docs" / "design" / "parity.json"
# Each page the app serves as a screen, and where to open it. A page parity.json maps to a screen must be here.
PAGES = {
    "/today": ["/today", "/today?break=start"],
    "/week/{monday}": [
        f"/week/{MONDAY}",
        f"/week/{MONDAY}?edit=2&away=1",
        f"/week/{MONDAY}?break=start",
        f"/week/{MONDAY}?times=windows&day=3",
        f"/week/{MONDAY}?times=blocked&day=3",
        f"/week/{MONDAY}?times=activity&day=3",
        f"/week/{MONDAY}?times=hours&day=3",
    ],
    "/session/{monday}/{session_id:sid}": [],  # the first session on the week page
    # Needs a finished activity: test_a_finished_workouts_stats_fit_the_screen.
    "/activity/{source}/{source_id:path}": [],
    "/season": ["/season"],
    # Not open yet with the default race; test_the_race_day_plan_fits_the_screen opens it.
    "/race": ["/race"],
    "/nutrition": ["/nutrition"],
    "/health": ["/health"],
    "/health/readiness": ["/health/readiness"],
    "/health/{key}": ["/health/hrv", "/health/resting-hr?range=3m"],
    "/settings": ["/settings"],
    "/settings/connections": ["/settings/connections"],
    "/settings/{slug}": [
        *(p.path for p in settings_view.PAGES.values() if p.section),
        "/settings/facilities?edit=pool",
    ],
    "/settings/connections/{slug}": [f"/settings/connections/{slug}" for slug in settings_view.SERVICES],
    # Off with the default settings, it leads back to Settings; Design parity measures it with the link on.
    "/settings/calendar/regenerate": ["/settings/calendar/regenerate"],
    "/settings/data/delete": ["/settings/data/delete"],
    # Off with the default settings, it leads back to the week; test_details_page.py measures it with the switch on.
    "/week/{monday}/details": [f"/week/{MONDAY}/details"],
    "/settings/data/reset": ["/settings/data/reset"],
    "/setup/{step}": [f"/setup/{n}" for n in range(1, 8)],
    "/setup/summary": ["/setup/summary"],
    "/sign-in": ["/sign-in"],
    # Without an identity provider it leads back to the sign-in page; tests/web/test_oidc.py covers it with one.
    "/sign-in/sso/callback": ["/sign-in/sso/callback"],
}


def test_every_screen_page_is_measured():
    pages = json.loads(PARITY.read_text(encoding="utf-8"))["pages"]
    screens = {path for path, screen in pages.items() if not screen.startswith("not a screen")}
    assert screens == set(PAGES), "measure each page the app serves as a screen at phone width"


def open_everything(page, path: str) -> None:
    if path.startswith("/settings"):
        # The Advanced split table and every activity's editor open, as an athlete opens them.
        page.evaluate("document.querySelectorAll('details.row-open, .act-edit').forEach(d => d.open = true)")


def every_path(page, base: str) -> list[str]:
    page.goto(f"{base}/week/{MONDAY}")
    session = page.locator('a[href^="/session/"]').first.get_attribute("href")
    # A decision's sheet (Your call), when the week has one: the default week does.
    decide = page.locator('a[href*="?decide="]').first
    sheet = [decide.get_attribute("href").split("#")[0]] if decide.count() else []
    return [*(path for paths in PAGES.values() for path in paths), session, *sheet]


def test_no_page_is_wider_than_its_screen(target, page, shared, capture):
    """Each page at the device's own width, captured; on a phone also at 360 and 320 px."""
    width = page.viewport_size["width"]
    wide = {}
    paths = every_path(page, shared.base)
    for path in paths:
        page.goto(shared.base + path)
        open_everything(page, path)
        capture(page, path)
        if problem := too_wide(page, width):
            wide[f"{path} at {width} px"] = problem
    if target.phone:
        for narrow in WIDTHS[1:]:
            page.set_viewport_size({"width": narrow, "height": 844})
            for path in paths:
                page.goto(shared.base + path)
                open_everything(page, path)
                if problem := too_wide(page, narrow):
                    wide[f"{path} at {narrow} px"] = problem
    assert not wide, wide


def finished_ride_and_swim(store) -> list[str]:
    """Two finished workouts with the widest tables: a ride with power and a swim with rests. Their pages."""
    start = datetime.combine(date.fromisoformat(MONDAY) - timedelta(days=2), time(8), UTC)
    records = [
        {
            "timestamp": start + timedelta(seconds=i),
            "power": 180 + i % 40,
            "heart_rate": 140,
            "cadence": 88,
            "distance": i * 8.0,
            "enhanced_altitude": 100 + i % 900 / 10,
        }
        for i in range(4500)
    ]
    laps = [{"total_timer_time": 900, "total_distance": 7200} for _ in range(5)]
    ride = Activity("garmin", "ride", "bike", "cycling", "A long ride in the hills", start, 4500.0, 36000.0)
    store.save_activity(ride, fit_file(records, laps=laps))
    later = start + timedelta(hours=4)
    beats = [{"timestamp": later + timedelta(seconds=i), "heart_rate": 140} for i in range(2540)]
    rests = [
        lap
        for _ in range(10)
        for lap in (
            {"total_timer_time": 224, "total_distance": 200, "avg_heart_rate": 140, "intensity": 0},
            {"total_timer_time": 30, "total_distance": 0, "intensity": 1},
        )
    ]
    swim = Activity("garmin", "swim", "swim", "lap_swimming", "Swim", later, 2540.0, 2000.0)
    store.save_activity(swim, fit_file(beats, laps=rests))
    return ["/activity/garmin/ride", "/activity/garmin/swim"]


def test_is_your_easy_training_working_fits_the_screen(target, own_page, fresh, capture):
    """The Health page's section with both sports, every reason a session is left out and the drift rows, in miles."""
    page, store, monday = own_page, fresh.store, date.fromisoformat(MONDAY)
    store.save_settings(store.settings().model_copy(update={"threshold_hr": 165, "distance_unit": DistanceUnit.MILES}))
    for n in range(40):
        sport, day = ("run", "bike")[n % 2], monday - timedelta(days=n * 2)
        start = datetime.combine(day, time(8), UTC)
        ride = "indoor_cycling" if sport == "bike" else "running"
        store.save_activity(Activity("garmin", f"a{n}", sport, ride, "A long and steady one", start, 5400.0, 15000.0))
        reading = aerobic.Reading(
            seconds=600 if n % 9 == 0 else 4500,
            output=2.8 if sport == "run" else 160.0,
            hr=140.0,
            per_beat=1.2 - n / 500,
            variation=0.4 if n % 7 == 0 else 0.03,
            drift=0.031,
            hr_known=0.5 if n % 11 == 0 else 1.0,
            hills=25.0 if n % 17 == 0 else 3.0,
        )
        store.save_aerobic_reading("garmin", f"a{n}", aerobic.VERSION, vars(reading))
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(fresh.base + "/health")
        section = page.locator("#aerobic")
        assert section.get_by_text("per mile faster at the same heart rate").is_visible()
        section.get_by_text("How it’s measured").click()
        assert section.get_by_text("your plan doesn’t change").is_visible()
        if width == WIDTHS[0] or not target.phone:
            capture(page, "/health aerobic")
        if problem := too_wide(page, width):
            wide[f"/health at {width} px"] = problem
    assert not wide, wide


def test_patterns_in_key_sessions_fit_the_screen(target, own_page, fresh, capture, monkeypatch):
    """The Health page's section with a pattern, no clear difference, and one with too little yet."""
    page, start = own_page, date.fromisoformat(MONDAY) - timedelta(days=300)
    found = patterns_page.Gathered(
        [
            KeySession(
                start + timedelta(days=2 * n),
                "run",
                n % 8 == 0 if n % 4 == 0 else n % 7 != 0,
                {Factor.SLEEP: n % 4 == 0, Factor.CARBS: n % 3 == 0, Factor.HRV: n % 30 == 0},
            )
            for n in range(120)
        ],
        eased=3,
        hot=2,
        old_targets=4,
        reading=True,
    )
    monkeypatch.setattr(patterns_page, "gather", lambda *args: found)
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(fresh.base + "/health")
        section = page.locator("#patterns")
        assert section.get_by_text("After short or poor nights you reached your targets in").is_visible()
        assert section.get_by_text("HRV: too little yet").is_visible()
        section.get_by_text("How it’s measured").click()
        assert section.get_by_text("your plan doesn’t change").is_visible()
        if width == WIDTHS[0] or not target.phone:
            capture(page, "/health patterns")
        if problem := too_wide(page, width):
            wide[f"/health at {width} px"] = problem
    assert not wide, wide


def test_a_race_on_the_way_is_added_and_fits_the_screen(target, own_page, fresh):
    """Settings, Race: the form asks for the distance its kind needs, and the race shows there, on Season and in its
    week, none wider than the screen."""
    page, store = own_page, fresh.store
    race_day = store.settings().race_date - timedelta(days=40)
    race_day -= timedelta(days=(race_day.weekday() - 5) % 7)  # a Saturday
    page.goto(fresh.base + "/settings/race")
    page.click("#tune-new > summary")
    form = page.locator("#tune-new")
    assert not form.get_by_label("Run distance").is_visible()
    form.get_by_label("Kind").select_option("run")
    assert form.get_by_label("Run distance").is_visible() and not form.get_by_label("Bike distance").is_visible()
    form.get_by_label("Name").fill("A rather long name for the harbour ten kilometres")
    form.get_by_label("Date").fill(race_day.isoformat())
    form.get_by_label("Run distance").fill("10")
    form.get_by_label("Priority").select_option("B")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url("**/settings/race?saved=true*")
    assert [r.day for r in store.settings().tune_ups] == [race_day]
    week = f"/week/{(race_day - timedelta(days=5)).isoformat()}"
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        for path in ("/settings/race", "/season", week):
            page.goto(fresh.base + path)
            assert page.locator("text=A rather long name for the harbour >> visible=true").count(), path
            if problem := too_wide(page, width):
                wide[f"{path} at {width} px"] = problem
    assert not wide, wide


def test_how_easy_training_was_fits_the_screen(target, own_page, fresh, capture):
    """The Season page's section with every sport, partly measured weeks, a too-hard note and its tables open."""
    page, store, monday = own_page, fresh.store, date.fromisoformat(MONDAY)
    plan = {"plan_start": monday - timedelta(weeks=12), "ftp_w": 245, "threshold_hr": 165, "swim_css_s_per_100m": 112}
    store.save_settings(store.settings().model_copy(update=plan))
    page.goto(fresh.base + "/season")  # the weeks are planned
    for week in range(1, 5):
        schedule = store.schedule(monday - timedelta(weeks=week)) or store.schedule(monday)
        for p in schedule.placements:
            sport = p.session.sport.value
            if sport not in ("swim", "bike", "run"):
                continue
            start = datetime.combine(monday - timedelta(weeks=week) + timedelta(days=p.day), p.start, UTC)
            sid, seconds = f"{week}-{p.session.id}", p.total_minutes * 60.0
            store.save_activity(Activity("garmin", sid, sport, sport, p.session.name, start, seconds, 1.0))
            effort = {
                "swim": {"laps": [[1200, 1000], [600, 400]]},
                "bike": {"of": 3600, "power": {"from": 200, "s": [3600]}},
                "run": None if week % 2 else {"of": 3600, "heart": {"from": 140, "s": [3600]}},
            }[sport]
            reading = aerobic.Reading(effort=effort)
            store.save_aerobic_reading("garmin", sid, aerobic.VERSION, vars(reading))
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(fresh.base + "/season")
        section = page.locator("#easy")
        assert section.get_by_role("heading", name="By week").is_visible()
        section.get_by_text("Easy share by sport, week by week").click()
        section.get_by_text("How it’s measured").click()
        assert section.get_by_text("your plan doesn’t change").is_visible()
        if width == WIDTHS[0] or not target.phone:
            capture(page, "/season easy")
        if problem := too_wide(page, width):
            wide[f"/season at {width} px"] = problem
    assert not wide, wide


def test_the_race_day_plan_fits_the_screen_and_keeps_its_ticks(target, own_page, fresh, capture):
    """The race-day plan in race week, with every table and list at its widest; a tick is saved as it is made, and on
    paper only the plan is left."""
    page, settings = own_page, fresh.store.settings()
    race = date.fromisoformat(MONDAY) + timedelta(days=6)
    fresh.store.save_settings(
        settings.model_copy(
            update={
                "race_date": race,
                "plan_start": race - timedelta(weeks=12),
                "race_type": "ironman",
                "goal_seconds": 13 * 3600,
                "ftp_w": 245,
                "run_threshold_s_per_km": 285,
                "swim_css_s_per_100m": 112,
                "distance_unit": DistanceUnit.MILES,
            }
        )
    )
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        for path in ("/race", "/race?edit=checklist", "/race?edit=transitions"):
            page.goto(fresh.base + path)
            if width == WIDTHS[0] or not target.phone:
                capture(page, path)
            if problem := too_wide(page, width):
                wide[f"{path} at {width} px"] = problem
    assert not wide, wide
    page.goto(fresh.base + "/race")
    assert not page.get_by_role("button", name="Save ticks").is_visible()
    with page.expect_response(lambda r: r.url.endswith("/race/ticks")) as saved:
        page.get_by_label("Helmet", exact=True).check()
    assert saved.value.status == 204
    page.reload()
    assert page.get_by_label("Helmet", exact=True).is_checked()
    page.emulate_media(media="print")
    assert page.get_by_role("heading", name="Checklist").is_visible()
    assert not page.locator(".tabs").is_visible() and not page.get_by_role("button", name="Print").is_visible()


def test_a_finished_workouts_stats_fit_the_screen(target, own_page, fresh, capture):
    page = own_page
    wide = {}
    store = fresh.store
    store.save_settings(store.settings().model_copy(update={"ftp_w": 245, "threshold_hr": 165}))
    for path in finished_ride_and_swim(store):
        for width in WIDTHS if target.phone else (page.viewport_size["width"],):
            page.set_viewport_size({"width": width, "height": 844})
            page.goto(fresh.base + path)
            assert page.get_by_role("heading", name="Laps").is_visible()
            if width == WIDTHS[0] or not target.phone:
                capture(page, path)
            if problem := too_wide(page, width):
                wide[f"{path} at {width} px"] = problem
    assert not wide, wide


def test_a_finished_weeks_review_fits_the_screen(target, own_page, fresh, capture):
    """The week before the seeded one, all its rides missed but one long activity that nothing planned; Today links to
    the review until it is opened."""
    page, store = own_page, fresh.store
    monday = date.fromisoformat(MONDAY)
    last = monday - timedelta(days=7)
    store.save_settings(store.settings().model_copy(update={"plan_start": last}))
    store.save_schedule(replace(store.schedule(monday), week_start=last))
    start = datetime.combine(last + timedelta(days=5), time(14), UTC)
    name = "An afternoon ride through the hills with an unusually long name"
    store.save_activity(Activity("garmin", "extra", "bike", "cycling", name, start, 5400.0, 40000.0))
    page.goto(fresh.base + "/today")
    page.get_by_role("link", name="Read the review").click()
    review = page.get_by_role("region", name="How week 1 went")
    review.get_by_role("heading", name="Key sessions").wait_for()  # the click doesn't wait for the page
    wide = {}
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"{fresh.base}/week/{last}")
        if width == WIDTHS[0] or not target.phone:
            capture(page, "/week finished")
        if problem := too_wide(page, width):
            wide[f"{width} px"] = problem
    assert not wide, wide
    page.goto(fresh.base + "/today")
    assert page.get_by_role("link", name="Read the review").count() == 0


def test_time_in_zones_switches_with_a_tap_or_the_arrow_keys(target, own_page, fresh):
    page, store = own_page, fresh.store
    store.save_settings(store.settings().model_copy(update={"ftp_w": 245, "threshold_hr": 165}))
    page.route("**/*.js*", lambda route: route.abort())  # the switch needs no script
    page.goto(fresh.base + finished_ride_and_swim(store)[0])
    card = page.locator(".zones-card")
    power, heart = card.get_by_text("By power, FTP 245 W"), card.get_by_text("By heart rate, threshold 165 bpm")
    assert power.is_visible() and not heart.is_visible()
    label = card.locator("label", has_text="Heart rate")
    label.tap() if target.phone else label.click()
    assert heart.is_visible() and not power.is_visible()
    assert not too_wide(page, page.viewport_size["width"])
    card.get_by_role("radio", name="Heart rate").focus()
    page.keyboard.press("ArrowLeft")
    assert power.is_visible() and not heart.is_visible()


def test_the_charts_say_the_values_under_the_pointer(target, own_page, fresh):
    """The mouse, a finger or the arrow keys over a finished workout's charts; the values never widen the page."""
    page = own_page
    path = finished_ride_and_swim(fresh.store)[0]
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(fresh.base + path)
        chart, values = page.locator(".chart-box:visible"), page.locator(".readout:visible")
        assert values.count() == 0
        chart.scroll_into_view_if_needed()
        box = chart.bounding_box()
        seen = []
        for share in (0.2, 0.5, 0.95):
            x, y = box["x"] + box["width"] * share, box["y"] + 60
            page.touchscreen.tap(x, y) if target.phone else page.mouse.move(x, y)
            text = values.inner_text()
            assert all(word in text for word in ("Time", "Distance", "Power", "Heart rate", "Elevation")), text
            seen.append(text)
            shown = values.bounding_box()
            assert shown["x"] >= box["x"] - 1 and shown["x"] + shown["width"] <= box["x"] + box["width"] + 1
            assert not too_wide(page, width)
        assert len(set(seen)) == 3
    # Off the chart, the values go.
    heading = page.get_by_role("heading", name="Over the workout")
    heading.tap() if target.phone else heading.hover()
    assert values.count() == 0
    # The keyboard, and what a screen reader says.
    chart.focus()
    page.keyboard.press("Home")
    first = chart.get_attribute("aria-valuetext")
    page.keyboard.press("ArrowRight")
    assert values.count() == 1 and chart.get_attribute("aria-valuetext") != first and "Power" in first
    page.keyboard.press("Escape")
    assert values.count() == 0


def outdoor_ride(store) -> str:
    """A finished ride around an invented square in open sea, without GPS near the end. Its page."""
    start = datetime.combine(date.fromisoformat(MONDAY) - timedelta(days=2), time(8), UTC)
    side = 600
    records = []
    for i in range(4 * side):
        leg, k = divmod(i, side)
        north, east = (k, side, side - k, 0)[leg], (0, k, side, side - k)[leg]
        lost = i >= 2280
        records.append(
            {
                "timestamp": start + timedelta(seconds=i),
                "power": 180,
                "heart_rate": 140,
                "distance": i * 8.0,
                "position_lat": None if lost else 30 + north * 7e-5,
                "position_long": None if lost else -40 + east * 8e-5,
            }
        )
    ride = Activity("garmin", "secret-id", "bike", "road_biking", "A ride at sea", start, 4.0 * side, 32.0 * side)
    store.save_activity(ride, fit_file(records))
    return "/activity/garmin/secret-id"


def test_the_charts_move_a_marker_along_the_route_and_nothing_outside_is_asked(target, own_page, fresh, capture):
    page, path = own_page, outdoor_ride(fresh.store)
    asked = []
    page.on("request", lambda r: asked.append(r.url))
    for width in WIDTHS if target.phone else (page.viewport_size["width"],):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(fresh.base + path)
        capture(page, path)
        assert not too_wide(page, width)
        route, chart = page.locator(".route-box:visible"), page.locator(".chart-box:visible")
        here = route.locator(".here")
        assert route.get_by_role("img", name="The route, 19.20 km.").count() == 1
        assert not here.is_visible()
        chart.scroll_into_view_if_needed()
        box, places = chart.bounding_box(), []
        for share in (0.3, 0.6, 0.85):
            x, y = box["x"] + box["width"] * share, box["y"] + 60
            page.touchscreen.tap(x, y) if target.phone else page.mouse.move(x, y)
            assert here.is_visible()
            places.append((here.get_attribute("cx"), here.get_attribute("cy")))
        assert len(set(places)) == 3
        # The keyboard: the end has no GPS, so no marker; the start has; Escape puts it away.
        chart.focus()
        page.keyboard.press("End")
        assert page.locator(".readout:visible").count() == 1 and not here.is_visible()
        page.keyboard.press("Home")
        assert here.is_visible()
        assert float(here.get_attribute("cx")) == pytest.approx(
            float(route.locator(".start").get_attribute("cx")), abs=3
        )
        page.keyboard.press("Escape")
        assert not here.is_visible()
    assert asked and all(url.startswith((fresh.base + "/", "data:")) for url in asked), asked


def test_streets_load_only_whats_on_screen_and_tell_the_map_service_no_more_than_the_site(target, own_page, fresh):
    page, store = own_page, fresh.store
    path = outdoor_ride(store)
    store.save_settings(store.settings().model_copy(update={"route_streets": True}))
    tiles, others = [], []
    pixel = '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"/>'

    def outside(route):  # never the real service
        if route.request.url.startswith(fresh.base):
            return route.continue_()
        (tiles if "//tile.openstreetmap.org/" in route.request.url else others).append(route.request)
        route.fulfill(content_type="image/svg+xml", body=pixel)

    page.route("**/*", outside)
    page.goto(fresh.base + path)
    box = page.locator(".route-box:visible")
    box.scroll_into_view_if_needed()
    page.wait_for_function(
        """() => [...document.querySelectorAll(".route-tiles img")]
          .every((i) => !i.getClientRects().length || (i.complete && i.naturalWidth))"""
    )
    assert not others
    assert len(tiles) == box.locator("img").count() <= 18  # the hidden size's aren't loaded
    for request in tiles:
        assert re.fullmatch(r"https://tile\.openstreetmap\.org/\d+/\d+/\d+\.png", request.url)
        headers = request.all_headers()
        assert headers.get("referer") == fresh.base + "/" and "cookie" not in headers
    credit = box.get_by_role("link", name="© OpenStreetMap contributors")
    assert credit.is_visible() and credit.get_attribute("href") == "https://www.openstreetmap.org/copyright"


@pytest.mark.devices("phone")
def test_a_finger_over_the_route_scrolls_the_page(target, own_page, fresh):
    if target.engine != "chromium":
        pytest.skip("only Chromium can be asked for a finger's scroll")
    page = own_page
    page.goto(fresh.base + outdoor_ride(fresh.store))
    page.locator(".route-box:visible").scroll_into_view_if_needed()
    box, before = page.locator(".route-box:visible").bounding_box(), page.evaluate("scrollY")
    page.context.new_cdp_session(page).send(
        "Input.synthesizeScrollGesture",
        {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2, "yDistance": -200},
    )
    assert page.evaluate("scrollY") > before + 100


@pytest.mark.devices("phone")
@pytest.mark.parametrize("width", WIDTHS)
def test_setup_forms_fit_a_phone_when_open_or_rejected(target, own_page, fresh, width):
    page, base = own_page, fresh.base
    page.set_viewport_size({"width": width, "height": 844})
    wide = {}
    # Step 6 with every activity and the Add an activity form open.
    page.goto(f"{base}/setup/6")
    page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    if problem := too_wide(page, width):
        wide["step 6, open"] = problem
    # Step 4 rejected: an emptied time.
    page.goto(f"{base}/setup/4")
    page.fill('input[name="rt_wd_1_start"]', "")
    with page.expect_navigation():
        page.locator('footer button[value="next"]').click()
    assert "not a time of day" in page.content()
    if problem := too_wide(page, width):
        wide["step 4, rejected"] = problem
    assert not wide, wide


@pytest.mark.devices("phone")
@pytest.mark.parametrize("width", WIDTHS)
def test_running_limited_and_home_hours_fit_a_phone(target, page, shared, width):
    """Running limited (its fields shown once Limited is picked) and the home training hours, in Settings and setup
    steps 3 and 5. Nothing is saved."""
    page.set_viewport_size({"width": width, "height": 844})
    wide = {}
    for path in ("/settings/hours", "/settings/facilities", "/setup/3", "/setup/5"):
        page.goto(shared.base + path)
        if page.locator('input[name=run_limited][value="1"]').count():
            page.check('input[name=run_limited][value="1"]', force=True)
            assert page.locator("input[name=run_longest]").is_visible()
        for name in ("home_weekdays", "home_weekends"):
            if page.locator(f"input[name={name}]").count():
                page.fill(f"input[name={name}]", "Mon, Wed, Fri 7:00–21:00")
        if problem := too_wide(page, width):
            wide[path] = problem
    assert not wide, wide


@pytest.mark.parametrize("scrolled", [False, True], ids=["top", "bottom"])
def test_the_header_and_tabs_are_on_screen_and_can_be_pressed(target, page, shared, scrolled):
    """At the top of a long page and scrolled to its end: the brand, Settings and each main tab can be pressed (the
    tab bar sits at the bottom of a phone's screen, in the top bar on a desktop)."""
    problems = {}
    for path in ("/today", f"/week/{MONDAY}", "/season", "/settings"):
        page.goto(shared.base + path)
        if scrolled:
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(100)
        tabs = page.locator("nav.tabs a.tab")
        checks = {tabs.nth(i).inner_text().strip(): tabs.nth(i) for i in range(tabs.count())}
        if not scrolled:  # the header scrolls away with the page; the tabs stay
            checks |= {"brand": page.locator(".topbar .brand"), "Settings": page.locator(".settings-link")}
        for name, locator in checks.items():
            if problem := pressable(page, locator):
                problems[f"{path} {name}"] = problem
    assert not problems, problems
    # And pressing a tab goes to its page.
    page.goto(f"{shared.base}/today")
    page.locator("nav.tabs a.tab", has_text="Season").click()
    page.wait_for_url("**/season")


def test_the_week_sheets_are_on_screen_with_their_buttons(target, page, shared, capture):
    """Away from home and Move… open over the week (a page of their own on a phone): each fits the
    screen, and its Save, Move or Cancel can be pressed once scrolled to."""
    width = page.viewport_size["width"]
    page.goto(f"{shared.base}/week/{MONDAY}")
    move = page.locator('a[role="menuitem"]', has_text="Move…").first.get_attribute("href")
    key = move.split("move=", 1)[1].split("#")[0]
    # On a phone Move… is a sheet in two steps, each with its own buttons; on a desktop, the dialog.
    phone = width < 900
    sheets = {
        "away": (f"/week/{MONDAY}?edit=4&away=1", ".we-save"),
        "move": (move, "#sheet .sh-foot .btn" if phone else ".move-panel .panel-actions .btn"),
    }
    if phone:
        page.goto(shared.base + move)
        day = page.locator("#sheet a.dl").first.get_attribute("href")
        sheets |= {
            "actions": (f"/week/{MONDAY}?act={key}", "#sheet .acts-list a"),
            "move time": (day, "#sheet button.btn-primary"),
        }
    problems = {}
    for name, (path, button) in sheets.items():
        page.goto(shared.base + path)
        if problem := too_wide(page, width):
            problems[f"{name} width"] = problem
        visible = page.locator(button).filter(visible=True).first
        visible.scroll_into_view_if_needed()
        page.wait_for_timeout(100)
        if problem := pressable(page, visible):
            problems[name] = problem
        capture(page, name)
    assert not problems, problems


# Every desktop width from a tablet's to a big monitor (the wide layout starts at 1600 px).
DESKTOP_WIDTHS = (900, 1024, 1280, 1440, 1920)

# What of the Week grid doesn't show at a width: an hour cut off by the page's edge, a column too narrow to use, and a
# block that sticks out of its day.
GRID_PROBLEMS_JS = """() => {
  const problems = [];
  const grid = document.querySelector(".tg");
  if (!grid || !grid.getClientRects().length) return ["no grid"];
  const width = document.documentElement.clientWidth;
  for (const h of grid.querySelectorAll(".axis .h, .axis .sun")) {
    const r = h.getBoundingClientRect();
    if (r.width && (r.left < 0 || r.right > width)) problems.push(`"${h.textContent.trim() || h.title}" is cut off`);
  }
  for (const col of grid.querySelectorAll(".col")) {
    const c = col.getBoundingClientRect();
    if (c.width && c.width < 90) problems.push(`a day is ${Math.round(c.width)} px wide`);
    for (const e of col.querySelectorAll(".ev")) {
      const r = e.getBoundingClientRect();
      if (r.width && (r.left < c.left - 0.5 || r.right > c.right + 0.5)) problems.push(`${e.innerText} sticks out`);
    }
  }
  return problems;
}"""


@pytest.mark.devices("desktop")
@pytest.mark.parametrize("width", DESKTOP_WIDTHS)
def test_the_week_grid_fits_a_desktop_with_its_hours(target, page, shared, width):
    """No sideways scrolling on the Week page, its hours whole, and each day's "…" on its own day's head when it
    shows."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"{shared.base}/week/{MONDAY}")
    assert too_wide(page, width) is None, too_wide(page, width)
    assert page.evaluate(GRID_PROBLEMS_JS) == []
    for day in ("Monday", "Thursday", "Sunday"):
        summary = page.locator(f'.tg summary[aria-label="Menu for {day}"]')
        if not summary.count():
            continue  # a day that is over has no menu
        head = summary.locator("xpath=ancestor::*[contains(@class, 'dh')][1]")
        head.hover()
        page.wait_for_timeout(50)
        s, h = summary.bounding_box(), head.bounding_box()
        assert s and h["x"] <= s["x"] and s["x"] + s["width"] <= h["x"] + h["width"] + 0.5, (
            f"{day}'s … is on its own head"
        )
        assert pressable(page, summary) is None
