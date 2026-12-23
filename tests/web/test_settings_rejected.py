"""A rejected Settings save: the page comes back with what was typed, the opened boxes still open and the error
next to its field, and nothing is saved. Every section of the form. Synthetic data only."""

from datetime import date
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Commute
from tri_planner.sources.geocoding import GeocodingError, Place
from tri_planner.web import form_refill
from tri_planner.web.app import create_app
from tri_planner.web.form_refill import ERROR_ID, Problem, refill

FORM = "settings-form"
VOID = {"input", "br", "img", "meta", "link", "hr", "source", "wbr", "col", "area", "base", "embed", "track"}


def fake_geocode(name: str) -> Place:
    if name != "Springfield":
        raise GeocodingError("No place found with that name. Try adding the region or country.")
    return Place(latitude=44.6, longitude=-79.4, timezone="America/Toronto")


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 6), geocode=fake_geocode)
    with TestClient(app) as c:
        yield sign_in(c)


class Page(HTMLParser):
    """The Settings form's fields as a browser sees them: values, ticks, choices, the boxes around them, and the
    error."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict]] = []
        self.in_form = False
        self.fields: list[dict] = []
        self.select: dict | None = None
        self.error_text: list[str] | None = None
        self.error = ""
        self.error_parents: list[tuple[str, dict]] = []
        self.notices: list[tuple[str, str]] = []  # (section id, text) of the notices inside sections
        self._notice: list[str] | None = None
        self.feed(html)

    def _boxes(self) -> list[dict]:
        return [a for t, a in self.stack if t == "details"]

    def _section(self) -> str | None:
        # The settings section (its id), not a card inside it.
        return next((a["id"] for t, a in reversed(self.stack) if t == "section" and a.get("id")), None)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("id") == FORM:
            self.in_form = True
        scoped = self.in_form or a.get("form") == FORM
        if tag in ("input", "select") and scoped and a.get("name"):
            f = {"tag": tag, "attrs": a, "boxes": self._boxes(), "section": self._section(), "options": []}
            self.fields.append(f)
            if tag == "select":
                self.select = f
        if tag == "option" and self.select is not None:
            self.select["options"].append(a)
        if tag == "span" and a.get("id") == ERROR_ID:
            self.error_text = []
            self.error_parents = list(self.stack)
        if tag == "p" and "notice" in (a.get("class") or "") and self._section():
            self._notice = []
        if tag not in VOID:
            self.stack.append((tag, a))

    def handle_data(self, data):
        if self.error_text is not None:
            self.error_text.append(data)
        if self._notice is not None:
            self._notice.append(data)

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False
        if tag == "select":
            self.select = None
        if tag == "span" and self.error_text is not None:
            self.error, self.error_text = "".join(self.error_text), None
        if tag == "p" and self._notice is not None:
            self.notices.append((self._section(), "".join(self._notice)))
            self._notice = None
        while self.stack:
            if self.stack.pop()[0] == tag:
                break

    def field(self, name: str) -> dict:
        return next(f for f in self.fields if f["attrs"]["name"] == name)

    def value(self, name: str) -> str:
        f = self.field(name)
        if f["tag"] == "select":
            chosen = [o for o in f["options"] if "selected" in o] or f["options"][:1]
            return chosen[0].get("value", "") if chosen else ""
        return f["attrs"].get("value", "")

    def ticked(self, name: str, value: str = "on") -> bool:
        f = next(f for f in self.fields if f["attrs"]["name"] == name and f["attrs"].get("value", "on") == value)
        return "checked" in f["attrs"]

    def is_open(self, name: str) -> bool:
        """Every box around the field is open."""
        return all("open" in box for box in self.field(name)["boxes"])

    def invalid(self) -> list[str]:
        return [f["attrs"]["name"] for f in self.fields if f["attrs"].get("aria-invalid") == "true"]

    def form(self) -> list[tuple[str, str]]:
        """What Save posts: every enabled field (a closed Add a commute's fields are disabled by its script)."""
        posted = []
        for f in self.fields:
            a = f["attrs"]
            kind = a.get("type", "text")
            if "disabled" in a or kind in ("submit", "button"):
                continue
            if any("add-commute" in (box.get("class") or "") and "open" not in box for box in f["boxes"]):
                continue
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    posted.append((a["name"], a.get("value", "on")))
            elif f["tag"] == "select":
                posted.append((a["name"], self.value(a["name"])))
            else:
                posted.append((a["name"], a.get("value", "")))
        return posted


def page_form(client, path: str) -> list[tuple[str, str]]:
    return Page(client.get(path).text).form()


def changed(form: list[tuple[str, str]], **values) -> list[tuple[str, str]]:
    """`form` with each named field set (added when the page left it out, like an empty Add a window)."""
    out = [(k, values[k] if k in values else v) for k, v in form]
    names = {k for k, _ in form}
    return out + [(k, v) for k, v in values.items() if k not in names]


def save(client, form) -> tuple[Page, object]:
    before = client.app.state.store.settings()
    r = client.post("/settings", data=_multi(form))
    assert r.status_code == 400, r.text[:500]
    assert "Not saved" in r.text
    assert client.app.state.store.settings() == before, "a rejected save stores nothing"
    return Page(r.text), r


def _multi(form):
    out: dict[str, list[str]] = {}
    for k, v in form:
        out.setdefault(k, []).append(v)
    return out


# One kind of rejected save per section of the form.


def test_race_a_bad_goal_time_keeps_what_was_typed(client):
    form = changed(
        page_form(client, "/settings/race"), race_name="Lakeside Sprint", goal_time="5h45", race_type="olympic"
    )
    page, _ = save(client, form)
    assert page.value("race_name") == "Lakeside Sprint" and page.value("goal_time") == "5h45"
    assert page.ticked("race_type", "olympic") and not page.ticked("race_type", "70.3")
    assert page.invalid() == ["goal_time"] and "h:mm:ss" in page.error
    assert page.field("goal_time")["section"] == "race"


def test_race_a_race_before_the_training_start(client):
    page, _ = save(client, changed(page_form(client, "/settings/race"), race_date="2026-11-01"))
    assert page.value("race_date") == "2026-11-01"
    assert page.invalid() == ["race_date"] and "after the training start" in page.error


def test_an_error_shows_once_and_the_top_of_the_page_points_to_it(client):
    r = client.post("/settings", data=_multi(changed(page_form(client, "/settings/race"), race_date="2026-11-01")))
    assert r.status_code == 400
    assert r.text.count("The race must be after the training start.") == 1
    assert 'id="not-saved">Not saved. <a href="#form-error">See what to change</a>.</p>' in r.text


def test_an_error_no_field_or_section_shows_stays_at_the_top(client, monkeypatch):
    import tri_planner.web.settings_routes as settings_routes

    def refuse(*args, **kwargs):
        raise settings_routes.Rejected("The plan can't be built.", None, None)

    monkeypatch.setattr(settings_routes, "settings_from_form", refuse)
    r = client.post("/settings", data=_multi(page_form(client, "/settings/race")))
    assert r.status_code == 400
    assert 'id="not-saved">Not saved: The plan can&#39;t be built.</p>' in r.text


def test_training_hours_out_of_order(client):
    page, _ = save(
        client,
        changed(page_form(client, "/settings/hours"), min_hours="15", max_hours="9", starting_hours_override="7"),
    )
    assert (page.value("min_hours"), page.value("max_hours")) == ("15", "9")
    assert page.value("starting_hours_override") == "7"
    assert page.invalid() == ["min_hours"] and "Minimum hours" in page.error


def test_training_a_split_that_does_not_add_up(client):
    page, _ = save(client, changed(page_form(client, "/settings/hours"), split_base_swim="50"))
    assert page.value("split_base_swim") == "50" and page.is_open("split_base_swim")
    assert page.invalid() == ["split_base_swim"] and "100%" in page.error


def test_training_a_season_too_long(client):
    page, _ = save(client, changed(page_form(client, "/settings/hours"), plan_start="2026-01-05"))
    assert page.value("plan_start") == "2026-01-05"
    assert page.invalid() == ["plan_start"] and "weeks before the race" in page.error


def test_thresholds_a_bad_pace(client):
    page, _ = save(client, changed(page_form(client, "/settings/thresholds"), ftp="250", run_pace="fast"))
    assert page.value("ftp") == "250" and page.value("run_pace") == "fast"
    assert page.invalid() == ["run_pace"] and "m:ss" in page.error


def test_strength_a_count_that_is_not_a_number(client):
    page, _ = save(
        client, changed(page_form(client, "/settings/strength"), strength_sessions="two", strength_split="full_body")
    )
    assert page.value("strength_sessions") == "two" and page.ticked("strength_split", "full_body")
    assert page.invalid() == ["strength_sessions"] and page.error == "Strength sessions: a whole number from 0 to 6."


def test_routine_a_bad_window_time(client):
    form = page_form(client, "/settings/routine")
    page, _ = save(client, changed(form, rt_wd_0_start="25:00", rt_wd_0_name="Dawn"))
    assert page.value("rt_wd_0_start") == "25:00" and page.value("rt_wd_0_name") == "Dawn"
    assert page.invalid() == ["rt_wd_0_start"] and "25:00 is not a time of day" in page.error
    assert page.field("rt_wd_0_start")["section"] == "routine"


def test_routine_add_a_window_stays_open_with_what_was_typed(client):
    form = changed(
        page_form(client, "/settings/routine"), rt_wd_new_name="Lunch", rt_wd_new_start="12:00", rt_wd_new_end="11:00"
    )
    page, _ = save(client, form)
    assert page.is_open("rt_wd_new_start")
    assert (page.value("rt_wd_new_name"), page.value("rt_wd_new_start"), page.value("rt_wd_new_end")) == (
        "Lunch",
        "12:00",
        "11:00",
    )
    assert page.invalid() == ["rt_wd_new_end"] and "has to end after it starts" in page.error


def test_routine_a_half_filled_new_commute_stays_open(client):
    assert client.app.state.store.settings().commute is None
    form = page_form(client, "/settings/routine")
    assert not any(k == "cm_route" for k, _ in form)  # closed, its fields are left out
    new = {"cm_route": "River path", "cm_km": "6", "cm_run": "on", "cm_run_minutes": "30", "cm_leave_home": "7:45"}
    page, _ = save(client, changed(form, **new, cm_days="2"))
    assert page.is_open("cm_route")
    assert page.value("cm_route") == "River path" and page.value("cm_run_minutes") == "30"
    assert page.value("cm_leave_home") == "7:45" and page.value("cm_leave_work") == ""
    assert page.ticked("cm_run") and page.ticked("cm_days", "2") and not page.ticked("cm_days", "0")
    assert page.invalid() == ["cm_leave_work"] and "when you leave work" in page.error


def test_routine_a_saved_commute_with_a_bad_time(client):
    store = client.app.state.store
    store.save_settings(store.settings().model_copy(update={"commute": Commute(route="Bridge")}))
    page, _ = save(
        client, changed(page_form(client, "/settings/routine"), cm_leave_work="17:75", cm_route="Bridge and park")
    )
    assert page.value("cm_route") == "Bridge and park" and page.value("cm_leave_work") == "17:75"
    assert page.invalid() == ["cm_leave_work"]


def test_routine_adjust_a_single_day_stays_open(client):
    form = changed(page_form(client, "/settings/routine"), rt_new_day="2", changeover_minutes="lots")
    page, _ = save(client, form)
    assert page.is_open("rt_new_day") and page.value("rt_new_day") == "2"
    assert page.invalid() == ["changeover_minutes"] and page.value("changeover_minutes") == "lots"


def test_facilities_bad_hours_keep_the_edit_row(client):
    form = changed(
        page_form(client, "/settings/facilities?edit=pool"), fac_pool_weekdays="6 till 8", home_treadmill="on"
    )
    page, _ = save(client, form)
    assert page.value("fac_pool_weekdays") == "6 till 8" and page.ticked("home_treadmill")
    assert page.invalid() == ["fac_pool_weekdays"] and page.error.startswith("Pool")


def test_other_activities_a_new_one_stays_open(client):
    form = changed(
        page_form(client, "/settings/activities"),
        act_new_name="Climbing",
        act_new_minutes="lots",
        act_new_intensity="easy",
    )
    page, _ = save(client, form)
    assert page.is_open("act_new_name") and page.value("act_new_name") == "Climbing"
    assert page.value("act_new_intensity") == "easy"
    assert page.invalid() == ["act_new_minutes"]


def test_other_activities_an_edited_one_stays_open(client):
    form = changed(page_form(client, "/settings/activities"), act_0_name="  ", act_0_minutes="80")
    page, _ = save(client, form)
    assert page.is_open("act_0_name") and page.value("act_0_minutes") == "80"
    assert page.invalid() == ["act_0_name"] and "needs a name" in page.error
    assert not page.is_open("act_1_name")  # untouched boxes stay closed


def test_location_a_place_not_found(client):
    page, _ = save(
        client,
        changed(
            page_form(client, "/settings/location"), place="Nowhere at all", body_weight="70.5", distance_unit="mi"
        ),
    )
    assert page.value("place") == "Nowhere at all" and page.value("body_weight") == "70.5"
    assert page.ticked("distance_unit", "mi")
    assert page.invalid() == ["place"] and "No place found" in page.error


def test_location_a_half_sweat_test_opens_its_box(client):
    page, _ = save(client, changed(page_form(client, "/settings/location"), sweat_before="71", sweat_after="70.2"))
    assert page.is_open("sweat_before") and page.value("sweat_after") == "70.2"
    assert page.invalid() == ["sweat_minutes"]


def test_rules_a_bad_weather_limit_opens_its_group(client):
    form = page_form(client, "/settings/app")
    wind = next(k for k, _ in form if k.startswith("wx_"))
    page, _ = save(client, changed(form, **{wind: "gusty", "pen_indoor": "9"}))
    assert page.is_open(wind) and page.value(wind) == "gusty" and page.value("pen_indoor") == "9"
    assert page.invalid() == [wind] and page.field(wind)["section"] == "rules"
    adapt = next(k for k, _ in form if k.startswith("ad_"))
    assert not page.is_open(adapt)


def test_an_empty_penalty(client):
    form = page_form(client, "/settings/app")
    penalty = next(k for k, _ in form if k.startswith("pen_"))
    page, _ = save(client, changed(form, **{penalty: ""}))
    assert page.invalid() == [penalty] and page.value(penalty) == ""


def test_the_error_sits_with_its_field_and_takes_the_focus(client):
    _, r = save(client, changed(page_form(client, "/settings/race"), goal_time="soon"))
    page = Page(r.text)
    field = page.field("goal_time")["attrs"]
    assert "autofocus" in field and ERROR_ID in field["aria-describedby"] and "invalid" in field["class"]
    # The message is inside the goal time's field, under its input.
    assert any("field" in (a.get("class") or "").split() for _, a in page.error_parents)
    # Not again at the top of the section: the top only points to it.
    assert page.notices == [("race", "Not saved. See what to change.")]


def test_a_save_that_works_still_saves(client):
    r = client.post("/settings", data=_multi(changed(page_form(client, "/settings/race"), race_name="Harbour 70.3")))
    assert r.status_code == 200 and "Saved." in r.text
    assert client.app.state.store.settings().race_name == "Harbour 70.3"


# The refill on its own.


class Posted(dict):
    def getlist(self, name):
        v = self.get(name, [])
        return v if isinstance(v, list) else [v]


def test_refill_without_a_field_puts_the_error_at_the_top_of_its_section():
    html = (
        '<form id="f"><section id="a"><div class="card-head"><h2>A</h2></div>'
        '<div class="field"><input name="x" value="1"></div></section></form>'
    )
    out = refill(html, "f", Posted(x="2"), Problem("Two windows overlap.", section="a"))
    page = Page(out.replace('id="f"', f'id="{FORM}"'))
    assert page.value("x") == "2" and page.notices == [("a", "Not saved: Two windows overlap.")]


def test_refill_leaves_other_forms_and_escapes_what_was_typed():
    html = '<form id="f"><input name="x" value=""></form><form id="g"><input name="x" value="kept"></form>'
    out = refill(html, "f", Posted(x='"><script>'), None)
    assert 'value="&quot;&gt;&lt;script&gt;"' in out and 'value="kept"' in out


def test_refill_unticks_a_box_left_unticked_but_not_a_disabled_one():
    html = (
        '<form id="f"><input type="checkbox" name="a" checked>'
        '<details><input type="checkbox" name="b" checked><input name="c" value=""></details>'
        '<details class="closed"><input type="checkbox" name="d" checked><input name="e" value=""></details></form>'
    )
    out = refill(html, "f", Posted(c=""), None)
    assert '<input type="checkbox" name="a">' in out and '<input type="checkbox" name="b">' in out
    assert '<input type="checkbox" name="d" checked>' in out
    assert "<details open>" in out  # unticking b is a change


def test_routine_overlapping_windows_point_at_a_window(client):
    form = dict(page_form(client, "/settings/routine"))
    page, _ = save(client, changed(page_form(client, "/settings/routine"), rt_wd_1_start=form["rt_wd_0_start"]))
    assert page.value("rt_wd_1_start") == form["rt_wd_0_start"] and "overlap" in page.error
    assert page.invalid() in (["rt_wd_0_name"], ["rt_wd_1_name"])


def test_an_error_no_field_shows_goes_at_the_top_of_its_section(client):
    form = dict(page_form(client, "/settings/routine"))
    page, _ = save(client, changed(page_form(client, "/settings/routine"), rt_wd_1_name=form["rt_wd_0_name"]))
    assert page.invalid() == [] and page.error == ""
    assert page.notices == [("routine", "Not saved: Weekdays: two windows share a name.")]
    assert page.value("rt_wd_1_name") == form["rt_wd_0_name"]


# Errors in the app's own words: the field and what it takes, never Pydantic's or Python's words.


@pytest.mark.parametrize(
    ("update", "message"),
    [
        ({"strength_sessions": "1.5"}, "Strength sessions: a whole number from 0 to 6."),
        ({"min_hours": 0}, "Hours a week: 3 to 30 h."),
        ({"body_weight_kg": 500}, "Body weight: 20 to 300 kg."),
        ({"body_weight_kg": "heavy"}, "Body weight: 20 to 300 kg."),
        ({"activities": [{"name": "", "minutes": 60}]}, "Activity name can't be empty."),
        ({"activities": [{"name": "Hockey", "minutes": 5}]}, "Usual length: a whole number from 15 to 600 min."),
        ({"commute": {"km": 0}}, "Route distance: more than 0 and at most 200 km."),
        ({"race_date": "June"}, "Race date: write a date, for example 2027-06-13."),
        ({"distance_unit": "furlong"}, "Pick one of the choices."),
    ],
)
def test_a_refused_setting_is_in_the_apps_words(update, message):
    from pydantic import ValidationError

    from tri_planner.core.settings import Settings

    with pytest.raises(ValidationError) as e:
        Settings.model_validate({**Settings().model_dump(), **update})
    assert form_refill.in_words(e.value) == message


def test_number_words_and_a_field_with_no_number():
    from tri_planner.web.form_refill import Limits, not_a_number, number_words

    assert number_words(Limits(0, 6, whole=True)) == "a whole number from 0 to 6"
    assert number_words(Limits(3, None), "h") == "at least 3 h"
    assert number_words(Limits(None, 50, whole=True)) == "a whole number, at most 50"
    assert number_words(Limits()) == "a number"
    assert not_a_number("Settings.body_weight_kg") == "Body weight: 20 to 300 kg."
    assert (
        not_a_number("Settings.max_sessions_per_day", whole=True)
        == "Most sessions in a day: a whole number from 1 to 4."
    )
    assert not_a_number(None, whole=True) == "Write a whole number here."
    # A message the app wrote itself is kept as it is.
    assert form_refill.in_words(ValueError("The race must be after today.")) == "The race must be after today."
