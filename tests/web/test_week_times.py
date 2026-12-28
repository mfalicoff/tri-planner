"""Edit times on the Week page (docs/design/screens/hours-drag.html): the bar of fields that is the form, what its
Save stores for each kind of time, and what it refuses, with the fields back as posted. Synthetic data only."""

import re
from datetime import date, time

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Facility
from tri_planner.planning.planner import BlockedTime, WeekEdits
from tri_planner.web import times_form

MONDAY = "2027-01-11"
WEEK = date(2027, 1, 11)
TIMES = f"/week/{MONDAY}/times"


@pytest.fixture
def client(tmp_path):
    from tri_planner.web.app import create_app

    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 12))  # a Tuesday
    with TestClient(app) as c:
        yield sign_in(c)


def fields(page: str) -> dict:
    """The form as the page holds it: every named field of the bar with its value, ticked boxes only."""
    start = page.index('id="times-form"')
    form = page[page.rindex("<form", 0, start) : page.index("</form>", start)]
    form = re.sub(r"<template.*?</template>", "", form, flags=re.S)
    out = {}
    for tag in re.findall(r"<input[^>]*>", form):
        name = re.search(r'name="([^"]*)"', tag)
        if not name or ('type="checkbox"' in tag and " checked" not in tag):
            continue
        value = re.search(r'value="([^"]*)"', tag)
        out[name.group(1)] = value.group(1) if value else "on"
    for name, body in re.findall(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', form, flags=re.S):
        picked = re.search(r'<option value="([^"]*)" selected', body) or re.search(r'<option value="([^"]*)"', body)
        out[name] = picked.group(1)
    return out


def bar(client, **query) -> dict:
    page = client.get(f"/week/{MONDAY}", params={"times": "windows", **query})
    assert page.status_code == 200
    return fields(page.text)


def save(client, form: dict, **changes):
    return client.post(TIMES, data={**form, **changes, "save": "1"}, follow_redirects=False)


def edits(client) -> WeekEdits:
    return client.app.state.store.edits(WEEK)


def test_the_entries_open_edit_times_on_their_kind_and_day(client):
    page = client.get(f"/week/{MONDAY}").text
    assert f'href="/week/{MONDAY}?times=windows&amp;day=3#times-form"' in page
    assert f'href="/week/{MONDAY}?times=blocked&amp;day=3#times-form"' in page
    assert f'href="/week/{MONDAY}?times=hours#times-form"' in page and "Add for this week" in page
    page = client.get(f"/week/{MONDAY}?times=blocked&day=3").text
    assert 'id="times-form"' in page and "Thursday&#39;s blocked time" in page
    assert "times being edited" in page and "week-times.js" in page
    assert "week-drag.js" not in page.split('id="times-form"')[1], "sessions can't be dragged while times are edited"


def test_the_bar_holds_every_day_still_to_come_and_none_that_is_over(client):
    form = bar(client)
    usual = client.app.state.store.settings().windows(3)
    assert form["w3_0_start"] == f"{usual[0].start.hour}:{usual[0].start.minute:02d}"
    assert form["w3_0_name"] == usual[0].name
    assert not [k for k in form if k.startswith(("w0_", "b0_", "a0_", "h0_"))], "Monday is over"
    assert "w6_rows" in form and any(k.startswith("h6_pool_") for k in form)


def test_saving_nothing_changes_nothing(client):
    r = save(client, bar(client))
    assert r.status_code == 303 and edits(client) == WeekEdits()


def test_a_window_resized_is_that_days_change_alone(client):
    form = bar(client)
    r = save(client, form, w3_0_end="7:00")
    assert r.status_code == 303
    changed = edits(client).windows
    assert list(changed) == [3] and changed[3][0].end == time(7, 0)


def test_a_new_window_and_one_removed(client):
    form = bar(client)
    new = {"w4_9_name": "Lunch", "w4_9_start": "14:00", "w4_9_end": "15:00", "w4_9_new": "1", "w4_9_was": ""}
    assert save(client, form, **new, w4_0_removed="on").status_code == 303
    names = [w.name for w in edits(client).windows[4]]
    assert "Lunch" in names and form["w4_0_name"] not in names


def test_same_windows_on_other_days_is_one_change(client):
    form = bar(client, day=3)
    assert save(client, form, w3_0_end="7:00", day="3", same_4="4", same_5="5").status_code == 303
    e = edits(client)
    assert sorted(e.windows) == [3, 4, 5] and all(e.windows[d][0].end == time(7, 0) for d in (3, 4, 5))
    assert any(sorted(g) == [3, 4, 5] for g in e.window_groups)


def refused(client, form: dict, message: str, field: str, **changes) -> str:
    r = save(client, form, **changes)
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]
    assert message in r.text and "Fix 1 time to save" in r.text
    assert edits(client) == WeekEdits(), "nothing is saved"
    tag = re.search(rf'<input[^>]*name="{field}"[^>]*>', r.text).group(0)
    assert "invalid" in tag and 'aria-invalid="true"' in tag
    back = fields(r.text)
    for name, value in changes.items():
        assert back[name] == value, "what was typed is still there"
    return r.text


def test_windows_may_touch_but_not_overlap(client):
    form = bar(client)
    end = form["w3_0_end"]
    assert save(client, form, w3_1_start=end).status_code == 303, "they touch"
    client.app.state.store.save_edits(WEEK, WeekEdits())
    form = bar(client)
    names = form["w3_0_name"], form["w3_1_name"]
    refused(client, form, f"Thursday: {names[0]} and {names[1]} overlap.", "w3_1_start", w3_1_start="6:30")


def test_the_shortest_window_is_30_minutes_and_blocked_time_15(client):
    form = bar(client)
    start = times_form._minute(form["w3_0_start"])
    short = times_form.clock_text(start + 15)
    refused(client, form, "Thursday: a window is at least 30 minutes.", "w3_0_end", w3_0_end=short)
    block = {"b3_0_start": form["w3_0_start"], "b3_0_end": times_form.clock_text(start + 10), "b3_0_new": "1"}
    refused(client, form, "Thursday: blocked time is at least 15 minutes.", "b3_0_end", **block)


def test_a_time_that_cant_be_read_is_refused_at_its_field(client):
    refused(client, bar(client), "is not a time of day", "w3_0_start", w3_0_start="dawn")


def test_blocked_time_inside_a_window_and_at_its_edge(client):
    form = bar(client)
    a, b = (times_form._minute(form[f"w3_0_{k}"]) for k in ("start", "end"))
    inside = {"b3_0_start": times_form.clock_text(a + 30), "b3_0_end": times_form.clock_text(a + 60), "b3_0_new": "1"}
    assert save(client, form, **inside).status_code == 303
    e = edits(client)
    assert [(x.weekday, times_form._minute(str(x.start)[:5])) for x in e.blocked] == [(3, a + 30)]
    assert 3 not in e.windows
    # At the window's end it changes the window's times instead.
    form = bar(client)
    a, b = (times_form._minute(form[f"w4_0_{k}"]) for k in ("start", "end"))
    edge = {"b4_5_start": times_form.clock_text(b - 30), "b4_5_end": times_form.clock_text(b), "b4_5_new": "1"}
    assert save(client, form, **edge).status_code == 303
    e = edits(client)
    assert len(e.blocked) == 1 and e.windows[4][0].end == times_form.parse_clock(times_form.clock_text(b - 30))


def test_blocked_time_outside_every_window_is_refused(client):
    form = bar(client)
    refused(
        client,
        form,
        "Thursday: blocked time has to be in a training window.",
        "b3_0_start",
        b3_0_start="1:00",
        b3_0_end="2:00",
        b3_0_new="1",
    )


def test_blocked_time_removed(client):
    store = client.app.state.store
    start = store.settings().windows(3)[0].start
    kept = BlockedTime(weekday=4, start=start, end=time(start.hour + 1, start.minute))
    store.save_edits(WEEK, WeekEdits(blocked=[BlockedTime(weekday=3, start=start, end=time(start.hour + 1)), kept]))
    form = bar(client)
    assert form["b3_0_was"] and save(client, form, b3_0_removed="on").status_code == 303
    assert edits(client).blocked == [kept]


def test_an_activity_added_moved_and_given_another_length(client):
    settings = client.app.state.store.settings()
    activity = settings.activities[0]
    form = bar(client)
    new = {"a5_0_name": activity.id, "a5_0_start": "16:00", "a5_0_end": "17:00", "a5_0_new": "1"}
    assert save(client, form, **new).status_code == 303
    added = [o for o in edits(client).activities if o.weekday == 5 and o.start == time(16, 0)]
    assert len(added) == 1 and added[0].activity == activity.id
    assert added[0].minutes == (None if activity.minutes == 60 else 60)
    # Taken off again, the week is the usual one.
    form = bar(client)
    starts = {k: v for k, v in form.items() if k.startswith("a5_") and k.endswith("_start")}
    row = next(k[: -len("_start")] for k, v in starts.items() if v == "16:00")
    assert save(client, form, **{f"{row}_removed": "on"}).status_code == 303
    assert edits(client).activities is None


def test_an_activity_shorter_than_15_minutes_is_refused(client):
    activity = client.app.state.store.settings().activities[0]
    new = {"a5_0_name": activity.id, "a5_0_start": "16:00", "a5_0_end": "16:10", "a5_0_new": "1"}
    refused(client, bar(client), "Saturday: an activity is at least 15 minutes.", "a5_0_end", **new)


def test_opening_hours_cut_a_session_and_are_saved_all_the_same(client):
    store = client.app.state.store
    form = bar(client)
    swim = max((p for p in store.schedule(WEEK).placements if p.session.sport.value == "swim"), key=lambda p: p.day)
    pool = f"h{swim.day}_{Facility.POOL.value}"
    rows = sorted({k.split("_")[2] for k in form if k.startswith(f"{pool}_") and k.endswith("_start")})
    assert rows, "the pool is open that day"
    closed = {f"{pool}_{i}_removed": "on" for i in rows}
    assert save(client, form, **closed).status_code == 303
    assert edits(client).hours == {Facility.POOL.value: {swim.day: []}}
    assert not [p for p in store.schedule(WEEK).placements if p.session.sport.value == "swim" and p.day == swim.day]
    page = client.get(f"/week/{MONDAY}?times=hours&day={swim.day}&place=pool").text
    assert "data-closed" in page and "Back to the usual hours" in page


def test_open_hours_under_30_minutes_and_overlapping_are_refused(client):
    form = bar(client)
    pool = f"h3_{Facility.POOL.value}"
    start = times_form._minute(form[f"{pool}_0_start"])
    short = {f"{pool}_0_end": times_form.clock_text(start + 20)}
    refused(client, form, "Pool on Thursday: open hours are at least 30 minutes.", f"{pool}_0_end", **short)
    more = {f"{pool}_7_start": form[f"{pool}_0_start"], f"{pool}_7_end": form[f"{pool}_0_end"], f"{pool}_7_new": "1"}
    r = save(client, form, **more)
    assert r.status_code == 400 and "Pool on Thursday: two of its open hours overlap." in r.text


def test_one_save_takes_every_kind_and_day_and_replans_once(client, monkeypatch):
    from tri_planner.web import week_routes

    calls = []
    real = week_routes.after_week_edit
    monkeypatch.setattr(week_routes, "after_week_edit", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    form = bar(client)
    pool = f"h5_{Facility.POOL.value}"
    assert save(client, form, w3_0_end="7:00", w4_0_end="7:00", **{f"{pool}_0_removed": "on"}).status_code == 303
    e = edits(client)
    assert sorted(e.windows) == [3, 4] and 5 in e.hours[Facility.POOL.value] and calls == [1]
    assert not e.window_groups, "each day is its own change"


def test_without_javascript_a_day_a_kind_and_add_post_the_bar_back_and_store_nothing(client):
    form = bar(client)
    r = client.post(TIMES, data={**form, "w3_0_end": "7:00", "day": "4", "show": "1"})
    assert r.status_code == 200 and "Friday&#39;s windows" in r.text and "1 day changed" in r.text
    assert fields(r.text)["w3_0_end"] == "7:00" and edits(client) == WeekEdits()
    r = client.post(TIMES, data={**fields(r.text), "show_kind": "blocked"})
    assert "Friday&#39;s blocked time" in r.text and fields(r.text)["w3_0_end"] == "7:00"
    r = client.post(TIMES, data={**fields(r.text), "add": "blocked:4:"})
    back = fields(r.text)
    assert back["b4_0_new"] == "1" and back["b4_0_start"] == back["w4_0_start"], "an hour at the first free time"
    assert edits(client) == WeekEdits()
    assert save(client, back).status_code == 303
    e = edits(client)
    assert sorted(e.windows) == [3, 4] or (3 in e.windows and e.blocked), "all of it is saved by Save"


def test_times_cant_change_while_a_draft_is_open(client):
    form = bar(client)
    page = client.get(f"/week/{MONDAY}").text
    for key in dict.fromkeys(re.findall(r'data-move="(s:[^"]+)"', page)):
        move = client.get(f"/week/{MONDAY}", params={"move": key}).text
        if where := re.search(r'name="where" value="([^"]+)">', move):
            day = re.search(r'name="day" value="(\d)"', move).group(1)
            client.post(f"/week/{MONDAY}/draft/move", data={"key": key, "day": day, "where": where.group(1)})
            break
    else:
        pytest.fail("no session's Move… offers another time")
    assert "Changes in the draft" in client.get(f"/week/{MONDAY}").text
    page = client.get(f"/week/{MONDAY}?times=windows").text
    assert 'id="times-form"' not in page and "Times can&#39;t change while a draft is open" in page
    assert save(client, form, w3_0_end="7:00").status_code == 303 and edits(client).windows == {}


def test_a_week_that_is_over_has_no_edit_times(client):
    page = client.get("/week/2027-01-04?times=windows").text
    assert 'id="times-form"' not in page
