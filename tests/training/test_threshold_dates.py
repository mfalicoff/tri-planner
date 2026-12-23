"""Each threshold has its own date, so a test result waits for its own sport's answer only."""

import json
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner.core.settings import Settings, ThresholdRecord, threshold_update
from tri_planner.planning.activity import Activity
from tri_planner.planning.plan import season
from tri_planner.planning.races import TESTS
from tri_planner.planning.sessions import Sport
from tri_planner.replanning.service import ensure_solved
from tri_planner.training import pace_check, threshold_tests
from tri_planner.training.pace_check import Suggestion
from tri_planner.training.threshold_tests import ThresholdResults
from tri_planner.web.app import create_app
from tri_planner.web.thresholds_form import threshold_fields, thresholds_from_form

FTP, RUN, CSS, HR = "ftp_w", "run_threshold_s_per_km", "swim_css_s_per_100m", "threshold_hr"
SET = date(2026, 12, 18)
BIKE_TEST, SWIM_TEST = date(2027, 1, 26), date(2027, 1, 28)
TODAY = date(2027, 1, 30)
ATHLETE = {FTP: 245, RUN: 285, CSS: 112, HR: 168}
WEEK_8 = next(w for w in season(Settings()) if w.number == 8)


def results(**values) -> ThresholdResults:
    days = {FTP: BIKE_TEST, CSS: SWIM_TEST, RUN: SWIM_TEST}
    return ThresholdResults(WEEK_8, days={k: days[k] for k in values}, **values)


def athlete(**changes) -> Settings:
    return Settings(**ATHLETE | {"thresholds_updated": SET} | changes)


def saved(settings: Settings, **values) -> Settings:
    """The settings after the Thresholds page is saved with these fields typed."""
    form = {"thresholds_shown": "1", **threshold_fields(settings), **values}
    return settings.model_copy(update=thresholds_from_form(settings, form, TODAY))


def reloaded(settings: Settings, *without: str) -> Settings:
    data = json.loads(settings.model_dump_json())
    return Settings.model_validate({k: v for k, v in data.items() if k not in without})


def as_before(**values) -> Settings:
    """Settings as they were saved when the thresholds shared one date."""
    history = [r.model_dump(mode="json") for r in values.pop("threshold_history", [])]
    return Settings.model_validate(ATHLETE | values | {"threshold_history": history})


def test_a_new_css_on_today_leaves_the_bike_test_waiting():
    new = pace_check.with_value(athlete(), Suggestion(Sport.SWIM, 112, 114, False, 2, False, ()), TODAY)
    new = reloaded(new)
    assert new.threshold_dates == {FTP: SET, RUN: SET, HR: SET, CSS: TODAY}
    assert results(ftp_w=256, swim_css_s_per_100m=108).new_for(new) == {FTP: 256}


def test_a_new_css_in_settings_leaves_the_bike_test_waiting():
    new = reloaded(saved(athlete(), css="1:54"))
    assert new.threshold_dates == {FTP: SET, RUN: SET, HR: SET, CSS: TODAY}
    assert results(ftp_w=256, swim_css_s_per_100m=108).new_for(new) == {FTP: 256}


def test_saving_the_form_unchanged_moves_no_date():
    settings = athlete()
    assert saved(settings) == settings
    assert results(ftp_w=256).new_for(saved(settings)) == {FTP: 256}


def test_threshold_heart_rate_moves_no_sports_date_nor_the_history():
    new = reloaded(saved(athlete(), threshold_hr="170"))
    assert new.threshold_dates == {FTP: SET, RUN: SET, CSS: SET, HR: TODAY}
    assert [r.day for r in new.threshold_history] == [SET]


def test_two_tests_in_one_week_each_wait_for_their_own_answer():
    # The bike result was answered with 250 W the day of the test, before the swim test.
    s = athlete()
    s = s.model_copy(update={FTP: 250} | threshold_update(s, {FTP: 250}, BIKE_TEST))
    assert results(ftp_w=256, swim_css_s_per_100m=108).new_for(s) == {CSS: 108}


def test_putting_a_threshold_back_the_same_day_still_answers_its_test():
    s = reloaded(saved(saved(athlete(), ftp="256"), ftp="245"))
    assert s.ftp_w == 245 and results(ftp_w=256).new_for(s) == {}


def test_no_history_at_all():
    assert Settings().threshold_dates == {}
    assert results(ftp_w=256).new_for(Settings()) == {FTP: 256}
    # Thresholds of no known date: only the one that changes gets one.
    s = reloaded(saved(Settings(**ATHLETE), css="1:54"))
    assert s.threshold_dates == {CSS: TODAY}
    assert results(ftp_w=256).new_for(s) == {FTP: 256}


# Settings saved before


def test_settings_saved_before_take_each_date_from_the_history():
    history = [
        ThresholdRecord(day=SET, ftp_w=245, run_threshold_s_per_km=290, swim_css_s_per_100m=115),
        ThresholdRecord(day=SWIM_TEST, ftp_w=245, run_threshold_s_per_km=285, swim_css_s_per_100m=115),
        ThresholdRecord(day=TODAY, ftp_w=245, run_threshold_s_per_km=285, swim_css_s_per_100m=112),
    ]
    s = as_before(thresholds_updated=TODAY, threshold_history=history)
    assert s.threshold_dates == {FTP: SET, RUN: SWIM_TEST, CSS: TODAY, HR: TODAY}
    # The run and swim results were used or answered; the bike one still waits.
    waiting = results(ftp_w=256, run_threshold_s_per_km=280, swim_css_s_per_100m=108)
    assert waiting.new_for(s) == {FTP: 256}
    assert reloaded(s) == s


def test_settings_saved_before_the_history_keep_the_shared_date():
    s = as_before(thresholds_updated=TODAY)
    assert set(s.threshold_dates) == {FTP, RUN, CSS, HR} and set(s.threshold_dates.values()) == {TODAY}
    assert results(ftp_w=256, swim_css_s_per_100m=108).new_for(s) == {}
    assert [r.day for r in s.threshold_history] == [TODAY]


def test_a_threshold_put_back_before_the_upgrade_stays_answered():
    """The day's record then changes nothing: which threshold it was isn't known, so none is offered again."""
    history = [
        ThresholdRecord(day=day, ftp_w=245, run_threshold_s_per_km=285, swim_css_s_per_100m=112) for day in (SET, TODAY)
    ]
    s = as_before(thresholds_updated=TODAY, threshold_history=history)
    assert results(ftp_w=256).new_for(s) == {}


# Keep mine


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Week 8's bike test done and synced, giving an FTP of 256 W (a stand-in reads its file)."""
    monkeypatch.setattr(threshold_tests, "_read", lambda store, a, *_: 256 if a.sport == "bike" else None)
    with TestClient(create_app(tmp_path / "t.db", today=lambda: TODAY)) as client:
        sign_in(client)
        store = client.app.state.store
        store.save_settings(athlete())
        ensure_solved(store, WEEK_8.start, through=WEEK_8.start)
        bike = next(p for p in store.schedule(WEEK_8.start).placements if p.session.name == TESTS[Sport.BIKE])
        start = datetime.combine(WEEK_8.start + timedelta(days=bike.day), bike.start, tzinfo=store.settings().zone())
        store.save_activity(Activity("garmin", "t1", "bike", "cycling", "Bike test", start, bike.minutes * 60), None)
        yield client


def test_keep_mine_declines_the_results_and_changes_no_threshold(client):
    store = client.app.state.store
    text = client.get("/settings/thresholds").text
    assert "FTP 256 W" in text and "Keep mine" in text and "New from tests" in client.get("/settings").text
    before = store.settings()
    assert "Saved." in client.post("/settings/thresholds/tests/keep").text
    assert store.settings() == before
    assert "Keep mine" not in client.get("/settings/thresholds").text
    assert "New from tests" not in client.get("/settings").text
    # Pressed again from an old tab, neither button does anything.
    client.post("/settings/thresholds/tests/keep")
    client.post("/settings/thresholds/tests")
    assert store.settings() == before
