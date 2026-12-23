"""The design parity check's own logic (scripts/design_parity.py), without a browser."""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import design_parity as parity  # noqa: E402


def test_parity_json_covers_every_design_state_and_page():
    assert parity.lint(parity.load()) == []


def test_a_new_page_without_a_design_fails(monkeypatch):
    monkeypatch.setattr(parity, "app_pages", lambda: ["/today", "/coach"])
    problems = parity.lint(parity.load())
    assert any(p.startswith("/coach:") for p in problems)


def test_a_verdict_without_a_render_fails():
    data = parity.load()
    data["states"]["today/travel-day"] = {"verdict": "deviates"}
    assert any(p.startswith("today/travel-day:") for p in parity.lint(data))


def test_a_design_state_without_a_verdict_fails():
    data = parity.load()
    del data["states"]["week/overfull"]
    assert any(p.startswith("week/overfull:") for p in parity.lint(data))


def test_every_scenario_a_state_uses_exists():
    import design_scenario

    assert {s.scenario for s in parity.STATES} <= set(design_scenario.SCENARIOS)


def _image(path: Path, size=(200, 300), box=None) -> Path:
    img = Image.new("RGB", size, (245, 245, 247))
    if box:
        ImageDraw.Draw(img).rectangle(box, fill=(20, 20, 30))
    img.save(path)
    return path


def test_identical_images_do_not_differ(tmp_path):
    a = _image(tmp_path / "a.png", box=(20, 20, 120, 60))
    b = _image(tmp_path / "b.png", box=(20, 20, 120, 60))
    assert parity.difference(a, b) == 0


def test_moved_content_differs(tmp_path):
    a = _image(tmp_path / "a.png", box=(20, 20, 120, 60))
    b = _image(tmp_path / "b.png", box=(20, 80, 120, 120))
    assert parity.difference(a, b, tmp_path / "side.jpg") > 0.1
    assert (tmp_path / "side.jpg").exists()


def test_a_longer_page_only_differs_where_it_has_content(tmp_path):
    a = _image(tmp_path / "a.png", size=(200, 300))
    b = _image(tmp_path / "b.png", size=(200, 400))
    assert parity.difference(a, b) == 0
    c = _image(tmp_path / "c.png", size=(200, 400), box=(0, 300, 199, 399))
    assert parity.difference(a, c) > 0.2


def _data(verdict: str, recorded: float = 0.0) -> dict:
    return {
        "tolerance_percent": 0.5,
        "states": {"week/default": {"verdict": verdict, "difference": {"phone-light": recorded}}},
    }


def test_a_state_that_matched_on_master_fails_when_it_drifts():
    failures, summary = parity.check(_data("matches"), _data("matches"), {"week/default": {"phone-light": 2.0}}, False)
    assert failures and "week/default" in failures[0]
    assert "regressed" in summary


def test_marking_a_regression_as_deviates_in_the_same_change_does_not_hide_it():
    head, base = _data("deviates", 2.0), _data("matches")
    failures, _ = parity.check(head, base, {"week/default": {"phone-light": 2.0}}, False)
    assert failures


def test_a_deviating_state_does_not_fail():
    failures, summary = parity.check(
        _data("deviates", 9.0), _data("deviates", 9.0), {"week/default": {"phone-light": 12.0}}, False
    )
    assert failures == []
    assert "| week/default | deviates | 12.0% | ok |" in summary


def test_an_accepted_deviation_is_guarded_at_its_recorded_difference():
    data = _data("accepted", 3.0)
    assert parity.check(data, data, {"week/default": {"phone-light": 3.4}}, False)[0] == []
    assert parity.check(data, data, {"week/default": {"phone-light": 4.0}}, False)[0]


def test_only_the_owner_accepts_a_deviation():
    failures, _ = parity.check(
        _data("accepted", 3.0), _data("deviates", 3.0), {"week/default": {"phone-light": 3.0}}, True
    )
    assert failures == ["week/default: only the owner can accept a deviation"]


def test_a_page_wider_than_its_screen_fails_even_when_its_design_is_as_wide():
    """A design drawn wider than the phone matched an app page with the same overflow: now neither passes."""
    data = _data("matches")
    overflows = {"week/default/phone-light": 448}
    failures, summary = parity.check(data, data, {"week/default": {"phone-light": 0.1}}, False, overflows)
    assert failures == ["week/default: the page scrolls sideways (phone-light is 448 px wide)"]
    assert "wider than the screen" in summary
    # Not even a deviating state may scroll sideways.
    assert parity.check(
        _data("deviates", 9.0), _data("deviates", 9.0), {"week/default": {"phone-light": 9.0}}, False, overflows
    )[0]
    assert parity.verdict({"phone-light": 0.1}, 0.5, too_wide=True) == "deviates"
    assert parity.verdict({"phone-light": 0.1}, 0.5) == "matches"


def test_the_example_week_is_the_schedulers_own_solve(tmp_path):
    """The example scenario's week 13 is what the scheduler places with one worker and the example seed, re-planned
    around what was done as the app does after a sync, so a re-plan with nothing changed moves nothing: a change
    drawn in the designs moves only what it makes the app move."""
    import design_scenario as ds
    import time_machine

    from tri_planner.planning.plan import season
    from tri_planner.replanning import service
    from tri_planner.storage.store import Store

    scenario = ds.SCENARIOS["example"]
    with time_machine.travel(scenario.now, tick=False):
        ds.seed(tmp_path / "example.db", "example")
        store = Store(tmp_path / "example.db")
        stored = store.schedule(ds.WEEK_13)
        week = next(w for w in season(store.settings()) if w.start == ds.WEEK_13)
        with ds._one_worker(ds.EXAMPLE_SEED):
            again = service.plan(store, week, scenario.today, now=scenario.now)

    def where(schedule):
        return sorted((p.session.id, p.day, p.window, p.start, p.minutes, p.indoor) for p in schedule.placements)

    assert where(stored) == where(again)
    assert where(stored) != where(ds.week_13()[0])
    # Monday's first session missed and the second partly done, as the drawn week has them.
    done = {a.source_id: a.duration_s / 60 for a in store.activities() if a.source_id.startswith("w13-")}
    monday = sorted((p for p in stored.placements if p.day == 0), key=lambda p: p.start)
    assert f"w13-{monday[0].session.id}" not in done
    assert done[f"w13-{monday[1].session.id}"] == 35
