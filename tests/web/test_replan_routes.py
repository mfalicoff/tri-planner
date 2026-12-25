"""Every action that re-plans holds its page (`static/replan-busy.js`): each POST route of the app is either matched by
the script's ACTIONS or listed here as one that doesn't re-plan, so a new route can't be left out unnoticed."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tri_planner.web.app import create_app

STATIC = Path(__file__).resolve().parents[2] / "src" / "tri_planner" / "static"
SCRIPT = (STATIC / "replan-busy.js").read_text(encoding="utf-8")

# The POST routes that solve nothing before they answer, and why.
NO_REPLAN = {
    "/sign-in": "signs in",
    "/sign-in/sso": "leaves for the identity provider",
    "/sign-out": "signs out",
    "/setup/restart": "empties the setup's draft",
    "/setup/{step}": "keeps a step of the setup's draft: only the summary plans",
    "/today/sources-hint/dismiss": "hides a hint",
    "/session/{monday}/{session_id}/log/remove": "removes a log, without running the rules that change the plan",
    "/session/{monday}/{session_id}/feel": "saves how a session felt",
    "/activity/{source}/{source_id:path}/feel": "saves how an activity felt",
    "/race/start": "the race-day plan's start time",
    "/race/lists/{part}": "the race-day plan's lists",
    "/race/ticks": "the race-day plan's ticks",
    "/garmin/remind-later": "hides the key's reminder",
    "/settings/garmin/key": "saves the key; its first sync runs after the page is back",
    "/settings/garmin/disconnect": "forgets the key",
    "/settings/health/token": "makes a token",
    "/settings/calendar/on": "the calendar feed",
    "/settings/calendar/regenerate": "the calendar feed",
    "/settings/calendar/off": "the calendar feed",
    "/settings/calendar/private": "the calendar feed",
    "/settings/thresholds/tests/keep": "declines the test results: the thresholds stay",
    "/settings/notifications": "what to be told about",
    "/settings/notifications/test": "sends a test message",
    "/settings/notifications/off": "turns notifications off",
    "/settings/data/reset": "empties the instance: there is no plan left to solve",
    "/settings/watch": "how workouts reach the watch; sending runs after the page is back",
    "/settings/watch/disconnect": "takes the sent workouts back",
    "/settings/garmin-connect": "signs in to Garmin Connect",
    "/settings/garmin-connect/code": "the code Garmin sent",
    "/settings/garmin-connect/disconnect": "forgets the sign-in",
    "/session/{monday}/{session_id}/send": "sends one workout to the watch",
    "/session/{monday}/{session_id}/garmin-connect": "sends one workout to Garmin Connect",
    "/api/jobs/{name}/run": "the jobs' JSON API, not posted from a page",
    "/api/health": "Apple Health's upload, sent by a phone's shortcut with its token, not from a page",
}


def actions() -> list[tuple[re.Pattern, str, str]]:
    """ACTIONS as the script has them: the path, what the pressed control says, what the note says."""
    block = SCRIPT[SCRIPT.index("const ACTIONS = [") : SCRIPT.index("];", SCRIPT.index("const ACTIONS = ["))]
    texts = dict(re.findall(r'const ([A-Z]+) = "([^"]+)";', SCRIPT))
    found = re.findall(r'\[/(\^.+?\$)/, "([^"]+)", (?:"([^"]+)"|([A-Z]+))\]', block)
    return [(re.compile(path), label, says or texts[name]) for path, label, says, name in found]


def example(path: str) -> str:
    """A route's path with something in each of its places."""
    return re.sub(r"\{[^}]+\}", "x1", path)


@pytest.fixture(scope="module")
def post_routes(tmp_path_factory) -> list[str]:
    app = create_app(tmp_path_factory.mktemp("busy") / "t.db", run_jobs=False, geocode=lambda name: None)
    with TestClient(app):
        return sorted({r.path for r in app.routes if "POST" in (getattr(r, "methods", None) or ())})


def test_the_script_has_its_actions():
    found = actions()
    assert len(found) == SCRIPT.count("[/^"), "an ACTIONS line this test can't read"
    assert len(found) >= 10
    for _, label, says in found:
        assert label.endswith("…") and says.endswith("…")


def test_every_post_route_holds_its_page_or_is_known_not_to_replan(post_routes):
    found = actions()
    unknown = [
        path for path in post_routes if path not in NO_REPLAN and not any(p.match(example(path)) for p, _, _ in found)
    ]
    assert not unknown, (
        f"{unknown}: a route that re-plans gets a line in replan-busy.js's ACTIONS, one that doesn't a line in "
        "NO_REPLAN here"
    )
    both = [path for path in post_routes if path in NO_REPLAN and any(p.match(example(path)) for p, _, _ in found)]
    assert not both, f"{both}: held by the script and listed as not re-planning"
    gone = sorted(set(NO_REPLAN) - set(post_routes))
    assert not gone, f"{gone}: no such route any more"


def test_every_action_is_a_route(post_routes):
    for pattern, _, _ in actions():
        assert any(pattern.match(example(path)) for path in post_routes), f"{pattern.pattern} matches no route"


@pytest.mark.parametrize(
    ("path", "says"),
    [
        ("/week/2026-12-07/sessions/run-1/skip", "Re-planning this week…"),
        ("/week/2026-12-07/draft/apply", "Re-planning this week…"),
        ("/session/2026-12-07/run-1/log", "Saving and updating your plan…"),
        ("/break/start", "Re-planning your weeks…"),
        ("/settings", "Saving and re-planning your weeks…"),
        ("/settings/calendars/work/remove", "Saving and re-planning your weeks…"),
        ("/setup/summary", "Creating your plan…"),
    ],
)
def test_what_the_note_says(path, says):
    assert next(text for pattern, _, text in actions() if pattern.match(path)) == says


def test_the_pages_load_the_script_and_its_styles(tmp_path):
    app = create_app(tmp_path / "t.db", run_jobs=False, geocode=lambda name: None)
    with TestClient(app) as client:
        setup = client.get("/setup/1").text
    base = (STATIC.parent / "templates" / "base.html").read_text(encoding="utf-8")
    for page in (setup, base):
        assert '<script src="/static/replan-busy.js" defer></script>' in page
        assert '<link rel="stylesheet" href="/static/replan-busy.css">' in page
    assert "prefers-reduced-motion: reduce" in (STATIC / "replan-busy.css").read_text(encoding="utf-8")
