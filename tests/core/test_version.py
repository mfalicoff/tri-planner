"""The version Settings shows, and the files release-please keeps in step."""

import json
import tomllib
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient
from signin import sign_in

from tri_planner import version
from tri_planner.web.app import create_app

ROOT = Path(__file__).parents[2]
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def test_the_build_says_its_version_and_commit():
    build = version.running({"TRI_PLANNER_COMMIT": COMMIT})
    assert build.version == tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert build.short_commit == "0123456" and build.commit_url.endswith(f"/commit/{COMMIT}")


def test_a_build_without_a_commit_or_with_something_else_says_none():
    for env in ({}, {"TRI_PLANNER_COMMIT": ""}, {"TRI_PLANNER_COMMIT": "main"}, {"TRI_PLANNER_COMMIT": '"><script>'}):
        build = version.running(env)
        assert build.commit is None and build.commit_url is None


def test_settings_shows_what_is_running(tmp_path, monkeypatch):
    monkeypatch.setenv("TRI_PLANNER_COMMIT", COMMIT)
    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 13), run_jobs=False)
    app.state.store.mark_set_up()
    with sign_in(TestClient(app)) as c:
        page = c.get("/settings").text
        assert f"Tri Planner {version.running().version}</a>" in page and ">0123456</a>" in page
        assert "0123456" not in c.get("/healthz").text  # open to anyone who reaches the app


def test_release_please_raises_every_place_that_holds_the_version():
    own = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    assert [p["version"] for p in lock["package"] if p["name"] == "tri-planner"] == [own]
    assert json.loads((ROOT / ".release-please-manifest.json").read_text()) == {".": own}
