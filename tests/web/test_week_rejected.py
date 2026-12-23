"""A refused Week page edit: the Week page comes back with the editor open, what was typed and the error next to its
field (or at the top of the page), and nothing is saved. Never a bare error page. Synthetic data only."""

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.planning.planner import WeekEdits

MONDAY = "2027-01-11"
WEEK = date(2027, 1, 11)


@pytest.fixture
def client(tmp_path):
    from tri_planner.web.app import create_app

    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 12))  # a Tuesday
    with TestClient(app) as c:
        yield sign_in(c)


def form_html(page: str, form_id: str) -> str:
    """The form `form_id` of the page, from its start tag to its end."""
    start = page.index(f'id="{form_id}"')
    return page[page.rindex("<form", 0, start) : page.index("</form>", start)]


def field(form: str, name: str) -> str:
    """The start tag of the input named `name`."""
    return re.search(rf'<input[^>]*name="{name}"[^>]*>', form).group(0)


def windows_form(client, day: int, *, removed: tuple[str, ...] = (), **extra) -> dict:
    """The day editor's form with the day's usual windows, `removed` ticked off, and `extra` fields."""
    form = {}
    for i, w in enumerate(client.app.state.store.settings().windows(day)):
        form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start)[:5], f"w_{i}_end": str(w.end)[:5]})
        if w.name in removed:
            form[f"w_{i}_removed"] = "on"
    form.update(extra)
    return form


def assert_not_saved(client) -> None:
    assert client.app.state.store.edits(WEEK) == WeekEdits()


def test_a_window_that_overlaps_keeps_the_editor_open_with_the_error_by_the_new_window(client):
    data = windows_form(client, 2, new_name="Hotel", new_start="6:30", new_end="7:00")
    r = client.post(f"/week/{MONDAY}/windows/2", data=data)
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]
    assert "Wednesday: Morning and Hotel overlap." in r.text and '{"detail"' not in r.text
    assert_not_saved(client)
    for form_id, error_id in (("editor", "form-error"), ("sheet-editor", "sheet-editor-error")):
        form = form_html(r.text, form_id)
        # What was typed is still there, in the opened Add a window, the error next to it.
        assert 'value="Hotel"' in field(form, "new_name")
        new_start = field(form, "new_start")
        assert 'value="6:30"' in new_start and "invalid" in new_start and f'aria-describedby="{error_id}"' in new_start
        assert re.search(r'<details class="we-add" open>', form)
        assert f'<span class="error" id="{error_id}">' in form
        assert form.index(f'id="{error_id}"') > form.index('name="new_end"')
    # Nothing on the page says "Not saved" at the top: the error is by its field.
    assert "Not saved:" not in r.text


def test_away_with_a_window_that_overlaps_keeps_the_days_and_whats_there(client):
    data = windows_form(
        client, 2, removed=("Midday", "Evening"), new_name="Hotel", new_start="6:00", new_end="7:00", away="1"
    )
    data.update({"from": "2", "to": "4", "there_treadmill": "1"})
    r = client.post(f"/week/{MONDAY}/away/2", data=data)
    assert r.status_code == 400 and "Wednesday: Morning and Hotel overlap." in r.text
    assert_not_saved(client)
    form = form_html(r.text, "editor")
    assert f'action="/week/{MONDAY}/away/2"' in form and "What's there" in form
    assert re.search(r'<option value="4"[^>]*selected', form)
    assert "checked" in field(form, "there_treadmill") and "checked" not in field(form, "there_pool")
    # Morning was kept, the others removed: as posted.
    assert "checked" not in field(form, "w_0_removed")
    assert "checked" in field(form, "w_1_removed") and "checked" in field(form, "w_2_removed")
    assert 'value="6:00"' in field(form, "new_start") and "invalid" in field(form, "new_start")


def test_a_new_away_starts_with_the_usual_windows_removed(client):
    form = form_html(client.get(f"/week/{MONDAY}?edit=2&away=1").text, "editor")
    for i in range(3):
        assert "checked" in field(form, f"w_{i}_removed")
    # Changing the day's windows alone keeps them.
    form = form_html(client.get(f"/week/{MONDAY}?edit=2").text, "editor")
    assert "checked" not in field(form, "w_0_removed")
    # Saved as offered, with a Hotel window, the days away have only the Hotel.
    data = windows_form(client, 2, removed=("Morning", "Midday", "Evening"), away="1")
    data.update({"from": "2", "to": "2", "new_name": "Hotel", "new_start": "6:00", "new_end": "7:00"})
    assert client.post(f"/week/{MONDAY}/away/2", data=data).status_code == 200
    assert [w.name for w in client.app.state.store.edits(WEEK).windows[2]] == ["Hotel"]


@pytest.mark.parametrize(
    ("change", "name", "message"),
    [
        ({"w_0_end": "25:00"}, "w_0_end", "Wednesday: 25:00 is not a time of day."),
        ({"w_1_end": "11:00"}, "w_1_end", "Wednesday: a window has to end after it starts."),
        ({"new_start": "20:00"}, "new_end", "Wednesday: An empty time is not a time of day."),
        ({"w_2_block_start": "18:00", "w_2_block_end": "17:30"}, "w_2_block_end", "blocked time has to end after"),
        ({"w_0_block_start": "6:30", "w_0_block_end": "7h7h"}, "w_0_block_end", "7h7h is not a time of day"),
    ],
)
def test_each_window_error_is_by_its_field(client, change, name, message):
    r = client.post(f"/week/{MONDAY}/windows/2", data=windows_form(client, 2, **change))
    assert r.status_code == 400 and message in r.text
    assert_not_saved(client)
    form = form_html(r.text, "editor")
    tag = field(form, name)
    assert "invalid" in tag and "autofocus" in tag
    for typed_name, typed in change.items():
        assert f'value="{typed}"' in field(form, typed_name)
    # The error sits in the window the field is in.
    error = form.index('id="form-error"')
    assert form.rindex('<div class="we-win', 0, error) == form.rindex('<div class="we-win', 0, form.index(tag))


def test_another_activity_that_cant_be_added_keeps_what_was_typed(client):
    data = {"activity": "hockey-game", "weekday": "3", "start": "20:30", "minutes": "5"}
    r = client.post(f"/week/{MONDAY}/activities/add", data=data)
    assert r.status_code == 400 and '{"detail"' not in r.text
    assert_not_saved(client)
    form = form_html(r.text, "add-activity")
    assert 'value="20:30"' in field(form, "start") and "invalid" in field(form, "minutes")
    assert 'value="5"' in field(form, "minutes") and '<span class="error" id="form-error">' in form
    assert re.search(r'<option value="3"[^>]*selected', form)
    assert '<details class="add-week" open>' in r.text
    # An activity that isn't in Settings.
    r = client.post(f"/week/{MONDAY}/activities/add", data={**data, "activity": "polo", "minutes": ""})
    assert r.status_code == 400 and "no such activity" in r.text
    assert "invalid" in re.search(r'<select[^>]*name="activity"[^>]*>', form_html(r.text, "add-activity")).group(0)


def test_blocked_time_that_ends_before_it_starts_keeps_what_was_typed(client):
    r = client.post(f"/week/{MONDAY}/blocked/add", data={"weekday": "4", "start": "19:00", "end": "18:00"})
    assert r.status_code == 400 and "Blocked time has to end after it starts." in r.text
    assert_not_saved(client)
    form = form_html(r.text, "add-blocked")
    assert 'value="19:00"' in field(form, "start") and "invalid" in field(form, "end")
    assert 'value="18:00"' in field(form, "end") and re.search(r'<option value="4"[^>]*selected', form)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("activities/9/remove", "no such activity this week"),
        ("blocked/9/remove", "no such blocked time"),
        ("windows/2/undo", "no change to undo"),
        ("away/swap/run-1/undo", "not away this week"),
        ("draft/move", "Choose a day and a time."),
    ],
)
def test_an_action_that_cant_happen_shows_the_week_with_why(client, path, message):
    r = client.post(f"/week/{MONDAY}/{path}")
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]
    assert '<p class="notice bad notice-line" role="alert">Not saved: ' in r.text and message in r.text
    assert "<h1>Week " in r.text


@pytest.mark.parametrize(
    ("path", "notice"),
    [
        ("away/2/undo", "undone"),
        ("changes/nothing/undo", "undone"),
        ("applied/0/undo", "undone"),
        ("draft/moves/0/undo", "gone"),
    ],
)
def test_an_undo_already_done_goes_back_to_the_week_saying_so(client, path, notice):
    # From a page left open in another tab: nothing is refused, the week's own address says what happened.
    r = client.post(f"/week/{MONDAY}/{path}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/week/{MONDAY}?notice={notice}"
    page = client.get(r.headers["location"]).text
    assert "in another tab or window" in page and "Not saved" not in page


def test_a_refused_move_keeps_move_open(client):
    key = re.findall(r'data-move="(s:[^"]+)"', client.get(f"/week/{MONDAY}").text)[0]
    r = client.post(f"/week/{MONDAY}/draft/move", data={"key": key, "day": 0, "window": "Morning", "position": 0})
    assert r.status_code == 400 and 'id="move"' in r.text and "Not saved:" in r.text
    # No day chosen: Move… is open to choose one.
    r = client.post(f"/week/{MONDAY}/draft/move", data={"key": key})
    assert r.status_code == 400 and 'id="move"' in r.text and "Choose a day and a time." in r.text


def test_skipping_the_commute_without_one(client):
    r = client.post(f"/week/{MONDAY}/commute/2/skip")
    assert r.status_code == 400 and "Not saved: There is no commute that day." in r.text


def test_a_refused_change_to_a_day_that_is_over_says_why_at_the_top(client):
    # Monday is over: it has no editor to show the error in.
    r = client.post(f"/week/{MONDAY}/windows/0", data=windows_form(client, 0, w_0_end="5:00"))
    assert r.status_code == 400 and "Not saved: Monday: a window has to end after it starts." in r.text
