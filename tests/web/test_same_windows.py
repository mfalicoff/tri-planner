"""Shift work: a day's windows for this week given to other days of the week too (Same windows on), as one change
with one Undo (synthetic data only)."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from rules import assert_hard_rules
from signin import sign_in

from tri_planner.planning.planner import week_windows
from tri_planner.web.app import create_app

MONDAY = "2027-01-11"
MONDAY_DATE = date(2027, 1, 11)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 12))  # a Tuesday: Monday is over
    with TestClient(app) as c:
        yield sign_in(c)


def shift_form(client, day: int, *also: int) -> dict:
    """``day``'s editor: Morning and Evening removed, After shift 14:45–20:00 added, the same on ``also``."""
    form = {}
    for i, w in enumerate(client.app.state.store.settings().windows(day)):
        form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
        if w.name in ("Morning", "Evening"):
            form[f"w_{i}_removed"] = "on"
    form.update({"new_name": "After shift", "new_start": "14:45", "new_end": "20:00"})
    form.update({f"same_{d}": str(d) for d in also})
    return form


def test_the_editor_offers_the_other_days_of_the_week(client):
    page = client.get(f"/week/{MONDAY}?edit=2").text
    assert "Same windows on" in page
    assert '<span class="chip" aria-disabled="true" aria-label="Monday, over">Mon</span>' in page
    assert 'aria-checked="true" aria-disabled="true" data-short="Wed"' in page
    assert 'name="same_3"' in page and 'name="same_1"' in page and 'name="same_0"' not in page
    assert "Save for this week" in page
    assert 'data-sessions="[{&#34;day&#34;: ' in page  # the note names what the new windows leave out


def test_the_same_windows_on_several_days_are_one_change_with_one_undo(client):
    store = client.app.state.store
    r = client.post(f"/week/{MONDAY}/windows/2", data=shift_form(client, 2, 3, 4))
    assert r.status_code == 200
    edits = store.edits(MONDAY_DATE)
    shift = [("Midday", "12:00:00", "13:00:00"), ("After shift", "14:45:00", "20:00:00")]
    for d in (2, 3, 4):
        assert [(w.name, str(w.start), str(w.end)) for w in edits.windows[d]] == shift
    assert edits.window_groups == [[2, 3, 4]]
    page = r.text
    assert page.count("You changed") == 1
    assert "You changed Wednesday to Friday&#39;s windows for this week: no morning or evening" in page
    assert "Wed to Fri windows" in page and "No morning or evening · after shift 14:45–20:00" in page
    schedule = store.schedule(MONDAY_DATE)
    assert not [p for p in schedule.placements if p.day in (2, 3, 4) and p.window in ("Morning", "Evening")]
    assert_hard_rules(store.settings(), schedule, windows=week_windows(store.settings(), edits), locked=set())
    # Change opens the editor on the first day with the same days picked.
    page = client.get(f"/week/{MONDAY}?edit=2").text
    assert 'name="same_3" value="3" checked' in page and 'name="same_4" value="4" checked' in page
    assert "Save Wed to Fri for this week" in page
    assert "Changing Wednesday's windows for this week, and Thursday&#39;s and Friday&#39;s" in page
    assert page.count('class="also-day"') + page.count(' also-day"') >= 2
    # One Undo, from any of its days, brings every day back.
    r = client.post(f"/week/{MONDAY}/windows/3/undo")
    assert r.status_code == 200
    edits = store.edits(MONDAY_DATE)
    assert not edits.windows and not edits.window_groups
    assert "You changed" not in r.text


def test_changing_one_of_the_days_on_its_own_takes_it_out_of_the_change(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/windows/1", data=shift_form(client, 1, 3, 5))
    assert store.edits(MONDAY_DATE).window_groups == [[1, 3, 5]]
    client.post(f"/week/{MONDAY}/windows/3", data=shift_form(client, 3))
    edits = store.edits(MONDAY_DATE)
    assert edits.window_groups == [[1, 5]]
    page = client.get(f"/week/{MONDAY}").text
    assert "You changed Tuesday and Saturday&#39;s windows" in page
    assert "You changed Thursday&#39;s windows" in page
    # Picking a day again replaces its own change.
    client.post(f"/week/{MONDAY}/windows/1", data=shift_form(client, 1, 3))
    assert store.edits(MONDAY_DATE).window_groups == [[1, 3]]


def test_days_that_are_over_cant_be_picked(client):
    r = client.post(f"/week/{MONDAY}/windows/2", data=shift_form(client, 2, 0))
    assert r.status_code == 400 and "Days that are over can&#39;t change." in r.text
    assert not client.app.state.store.edits(MONDAY_DATE).windows
