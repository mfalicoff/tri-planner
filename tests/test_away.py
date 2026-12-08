"""Days away from home for one week: the day editor's Away section, the week after, and no commute while away
(synthetic data only)."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from signin import sign_in
from test_commute import design_settings

from tri_planner.app import create_app
from tri_planner.plan import season
from tri_planner.planner import Away, AwayThing, WeekEdits, plan_week

MONDAY = "2027-01-11"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db", today=lambda: date(2027, 1, 12))  # a Tuesday
    with TestClient(app) as c:
        yield sign_in(c)


def away_form(client, day: int, start: int, end: int, *there: str, keep: tuple[str, ...] = (), **extra) -> dict:
    """The editor's form for ``day``: away from ``start`` to ``end`` with ``there``, the usual windows removed but
    ``keep``, and a Hotel window 6:00–7:00."""
    form = {"away": "1", "from": str(start), "to": str(end)}
    for i, w in enumerate(client.app.state.store.settings().windows(day)):
        form.update({f"w_{i}_name": w.name, f"w_{i}_start": str(w.start), f"w_{i}_end": str(w.end)})
        if w.name not in keep:
            form[f"w_{i}_removed"] = "on"
    form.update({"new_name": "Hotel", "new_start": "6:00", "new_end": "7:00"})
    form.update({f"there_{t}": "1" for t in there})
    form.update(extra)
    return form


def test_the_days_menu_opens_away_from_home(client):
    r = client.get(f"/week/{MONDAY}")
    assert "Away from home…" in r.text and f"/week/{MONDAY}?edit=2&amp;away=1" in r.text
    r = client.get(f"/week/{MONDAY}?edit=2&away=1")
    assert "Away from home" in r.text and "What's there" in r.text and "Running outdoors" in r.text
    assert f'action="/week/{MONDAY}/away/2"' in r.text and "Windows Wed" in r.text
    # Days already over aren't offered: the editor's own day is the first it can start.
    assert '<option value="1"' in r.text and '<option value="0"' not in r.text
    # Without Away from home…, the editor is the day's windows alone.
    r = client.get(f"/week/{MONDAY}?edit=2")
    assert "What's there" not in r.text and f'action="/week/{MONDAY}/windows/2"' in r.text


def test_days_away_with_whats_there_and_a_window_only_on_those_days(client):
    store = client.app.state.store
    r = client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors", "treadmill"))
    assert r.status_code == 200
    edits = store.edits(date(2027, 1, 11))
    assert [(a.days, a.there) for a in edits.away] == [([2, 3, 4], [AwayThing.RUN_OUTDOORS, AwayThing.TREADMILL])]
    for d in (2, 3, 4):
        assert [(w.name, str(w.start), str(w.end)) for w in edits.windows[d]] == [("Hotel", "06:00:00", "07:00:00")]
    assert store.settings().windows(2) != edits.windows[2]  # the usual routine stays as it is
    page = r.text
    assert "You&#39;re away Wednesday to Friday" in page and "Away Wednesday to Friday" in page
    assert "Running outdoors, treadmill · Hotel 6:00–7:00" in page
    assert "6:00–7:00 · this week" in page
    # The Hotel row has cells only on its days: no "No hotel window on Mondays".
    assert "No hotel window" not in page
    assert page.count('class="away-tag"') >= 6  # desktop heads and phone days
    assert "Away: running outdoors, treadmill. Hotel is 6:00–7:00 this week." in page
    # Nothing is placed in a removed window on a day away.
    schedule = store.schedule(date(2027, 1, 11))
    assert all(p.window == "Hotel" for p in schedule.placements if p.day in (2, 3, 4) and p.minutes)
    # The editor opened on a day away shows its days and what's there.
    r = client.get(f"/week/{MONDAY}?edit=3")
    assert "What's there" in r.text and 'name="there_treadmill" value="1" checked' in r.text
    assert 'name="there_pool" value="1">' in r.text


def test_undo_brings_back_the_usual_days(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/blocked/add", data={"weekday": "3", "start": "18:00", "end": "19:00"})
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4, "run_outdoors"))
    edits = store.edits(date(2027, 1, 11))
    assert not [b for b in edits.blocked if b.weekday == 3]  # Thursday's evening is gone while away
    r = client.post(f"/week/{MONDAY}/away/3/undo")
    assert r.status_code == 200 and "You&#39;re away" not in r.text
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.windows
    assert [(str(b.start), str(b.end)) for b in edits.blocked if b.weekday == 3] == [("18:00:00", "19:00:00")]
    assert client.post(f"/week/{MONDAY}/away/3/undo").status_code == 400


def test_switching_away_off_or_saving_other_days_replaces_the_away(client):
    store = client.app.state.store
    client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 2, 4))
    # Thursday to Saturday instead: Wednesday is at home again.
    client.post(f"/week/{MONDAY}/away/3", data=away_form(client, 3, 3, 5, "gym"))
    edits = store.edits(date(2027, 1, 11))
    assert [(a.days, a.there) for a in edits.away] == [([3, 4, 5], [AwayThing.GYM])]
    assert sorted(edits.windows) == [3, 4, 5]
    # The switch off ends it.
    client.post(f"/week/{MONDAY}/away/4", data={"from": "4", "to": "4"})
    edits = store.edits(date(2027, 1, 11))
    assert not edits.away and not edits.windows


def test_days_away_must_hold_the_day_and_not_be_over(client):
    assert client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 0, 2)).status_code == 400
    assert client.post(f"/week/{MONDAY}/away/2", data=away_form(client, 2, 3, 4)).status_code == 400
    with pytest.raises(ValidationError):
        Away(days=[1, 3])


def test_no_commute_on_a_day_away():
    settings = design_settings()
    week = season(settings)[3]
    home = plan_week(settings, week, WeekEdits())
    commuted = {p.day for p in home.placements if p.legs}
    assert commuted
    day = min(commuted)
    edits = WeekEdits(away=[Away(days=[day], there=[AwayThing.RUN_OUTDOORS])])
    away = plan_week(settings, week, edits)
    assert not [p for p in away.placements if p.legs and p.day == day]
