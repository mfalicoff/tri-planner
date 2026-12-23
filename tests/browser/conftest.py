"""The browser suite: the app's pages, key flows and keyboard use in Chromium, Firefox and WebKit (Safari's engine),
each on a desktop and on a phone. Synthetic data only.

Each test that takes ``target`` runs once per engine and device: ``chromium-desktop``, ``chromium-phone``,
``firefox-desktop``, ``firefox-phone``, ``webkit-desktop`` and ``webkit-phone`` (an iPhone). A test marked
``@pytest.mark.devices("phone")`` runs on phones only.

- ``TRI_PLANNER_BROWSERS`` picks the engines (``firefox,webkit``) and ``TRI_PLANNER_DEVICES`` the devices
  (``phone``); all of them by default. CI runs each engine and device in a job of its own, side by side.
- An engine that isn't installed (or can't start on this machine) is skipped, saying why, unless
  ``TRI_PLANNER_BROWSERS_REQUIRED=1``, as in CI, where it fails instead.
- ``TRI_PLANNER_BROWSER_CAPTURES=<folder>`` saves a whole-page capture of each page a test checks, one folder per
  engine and device, for a person to look over (CI keeps them as an artifact).
- Chromium is the flake's (``TRI_PLANNER_DESIGN_CHROME``) when it's set, else Playwright's.

One seeded instance is shared by the tests that only read; a test that changes something gets its own instance, a
copy of the seeded database, so tests don't depend on each other's order. The app's ``today`` and ``now`` are fixed
and the browser's clock zone is the athlete's (UTC by default), so nothing reads the machine's clock.
"""

import os
import re
import socket
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from signin import PASSWORD

from tri_planner.web.app import create_app

ENGINES = ("chromium", "firefox", "webkit")
DEVICES = ("desktop", "phone")
TODAY = date(2026, 12, 9)  # the Wednesday of the default plan's first week
NOW = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)  # early on it: Monday and Tuesday are over, Wednesday is ahead
MONDAY = "2026-12-07"
ACTION = 30_000  # how long an action or a wait may take, CI machines being slower than a laptop
SEEDED = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)  # when the seeded instance's week was solved
DESKTOP = {"viewport": {"width": 1440, "height": 900}}
PHONE_WIDTH = 390
# The phones: WebKit as an iPhone (Safari), Chromium as an Android phone, Firefox at the same width (Firefox has no
# mobile mode in Playwright).
PHONES = {
    "chromium": {
        "viewport": {"width": PHONE_WIDTH, "height": 844},
        "device_scale_factor": 3,
        "is_mobile": True,
        "has_touch": True,
    },
    "firefox": {"viewport": {"width": PHONE_WIDTH, "height": 844}, "has_touch": True},
    "webkit": "iPhone 15",
}


def wanted_engines() -> list[str]:
    text = os.environ.get("TRI_PLANNER_BROWSERS", "")
    names = [n.strip().lower() for n in text.split(",") if n.strip()] or list(ENGINES)
    unknown = set(names) - set(ENGINES)
    if unknown:
        raise pytest.UsageError(f"TRI_PLANNER_BROWSERS: unknown engine {', '.join(sorted(unknown))}")
    return names


def wanted_devices(devices) -> list[str]:
    text = os.environ.get("TRI_PLANNER_DEVICES", "")
    names = [n.strip().lower() for n in text.split(",") if n.strip()] or list(DEVICES)
    unknown = set(names) - set(DEVICES)
    if unknown:
        raise pytest.UsageError(f"TRI_PLANNER_DEVICES: unknown device {', '.join(sorted(unknown))}")
    return [d for d in devices if d in names]


def required() -> bool:
    return os.environ.get("TRI_PLANNER_BROWSERS_REQUIRED", "") not in ("", "0")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call":
        item.failed = report.failed
    return report


def pytest_configure(config):
    config.addinivalue_line("markers", "devices(*names): run only on these devices (desktop, phone)")


def pytest_generate_tests(metafunc):
    if "target" not in metafunc.fixturenames:
        return
    marker = metafunc.definition.get_closest_marker("devices")
    devices = wanted_devices(marker.args if marker else DEVICES)
    targets = [(e, d) for e in wanted_engines() for d in devices]
    metafunc.parametrize("target", targets, ids=[f"{e}-{d}" for e, d in targets], indirect=True)


class Engines:
    """Playwright and each engine launched once, or why it couldn't be. Playwright runs an event loop while it's open,
    so it is closed as soon as the browser tests are done: a test after them may run its own (``asyncio.run``)."""

    def __init__(self) -> None:
        self._session = None
        self.playwright = None
        self.browsers: dict[str, object] = {}

    def start(self):
        if self.playwright is None:
            from playwright.sync_api import sync_playwright

            self._session = sync_playwright()
            self.playwright = self._session.start()
        return self.playwright

    def stop(self) -> None:
        for b in self.browsers.values():
            if not isinstance(b, str):
                b.close()
        self.browsers.clear()
        if self._session is not None:
            self._session.__exit__(None, None, None)
        self._session = self.playwright = None

    def browser(self, engine: str):
        playwright = self.start()
        if engine not in self.browsers:
            try:
                kind = getattr(playwright, engine)
                chrome = os.environ.get("TRI_PLANNER_DESIGN_CHROME") if engine == "chromium" else None
                self.browsers[engine] = kind.launch(executable_path=chrome or None)
            except Exception as e:  # noqa: BLE001 - the engine isn't installed or can't start here
                # Playwright's message in a line: "Executable doesn't exist at …" or "Host system is missing
                # dependencies to run browsers. Missing libraries: …", without its box drawing.
                why = " ".join(re.sub(r"[║╔╗╚╝═]", " ", str(e)).replace("BrowserType.launch:", "").split())
                self.browsers[engine] = (
                    f"{engine} can't start on this machine ({why[:160] or type(e).__name__}). "
                    f"Install it with `uv run playwright install --with-deps {engine}`, "
                    "or rely on the browser tests in CI."
                )
        b = self.browsers[engine]
        if isinstance(b, str):
            if required():
                pytest.fail(b)
            pytest.skip(b)
        return b


ENGINE_SESSION = Engines()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    if nextitem is None or "target" not in getattr(nextitem, "fixturenames", ()):
        ENGINE_SESSION.stop()
    return result


@dataclass
class Target:
    engine: str
    device: str
    browser: object
    options: dict

    @property
    def phone(self) -> bool:
        return self.device == "phone"

    @property
    def name(self) -> str:
        return f"{self.engine}-{self.device}"


@pytest.fixture
def target(request) -> Target:
    engine, device = request.param
    browser = ENGINE_SESSION.browser(engine)
    playwright = ENGINE_SESSION.playwright
    if device == "desktop":
        options = dict(DESKTOP)
    elif isinstance(PHONES[engine], str):
        options = dict(playwright.devices[PHONES[engine]])
        options.pop("default_browser_type", None)
    else:
        options = dict(PHONES[engine])
    return Target(engine, device, browser, options)


@dataclass
class Instance:
    base: str
    app: object

    @property
    def store(self):
        return self.app.state.store

    def set_clock(self, now: datetime) -> None:
        """The instance's clock and day from here on."""
        self.app.state.test_clock.update(today=now.date(), now=now)


def _make_app(db: Path, today: date = TODAY, now: datetime = NOW):
    clock = {"today": today, "now": now}
    app = create_app(
        db, today=lambda: clock["today"], now=lambda: clock["now"], run_jobs=False, geocode=lambda name: None
    )
    app.state.test_clock = clock
    app.state.auth.failure_delay = 0
    return app


@contextmanager
def serve(app):
    import uvicorn

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the app didn't start")
            threading.Event().wait(0.02)
        yield Instance(f"http://127.0.0.1:{port}", app)
    finally:
        server.should_exit = True
        thread.join()


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory) -> Path:
    """A database past its setup with the default settings (a pool, two other activities), the password set and
    this week solved on its Monday, before any of it was over (so Monday and Tuesday have sessions to log)."""
    from fastapi.testclient import TestClient

    db = tmp_path_factory.mktemp("seed") / "seed.db"
    app = _make_app(db, today=SEEDED.date(), now=SEEDED)
    app.state.auth.set_password(PASSWORD)
    app.state.store.mark_set_up()
    with TestClient(app) as c:
        r = c.post("/sign-in", data={"password": PASSWORD}, follow_redirects=False)
        assert r.status_code == 303, r.text
        assert c.get(f"/week/{MONDAY}").status_code == 200
    return db


def copy_db(source: Path, to: Path) -> Path:
    with sqlite3.connect(source) as a, sqlite3.connect(to) as b:
        a.backup(b)
    return to


@pytest.fixture(scope="session")
def shared(seeded_db, tmp_path_factory):
    """The seeded instance the read-only tests share."""
    db = copy_db(seeded_db, tmp_path_factory.mktemp("shared") / "t.db")
    with serve(_make_app(db)) as instance:
        yield instance


@pytest.fixture
def fresh(seeded_db, tmp_path):
    """An instance of its own, a copy of the seeded one, for a test that changes something."""
    with serve(_make_app(copy_db(seeded_db, tmp_path / "t.db"))) as instance:
        yield instance


@pytest.fixture
def blank(tmp_path):
    """A new instance before its setup."""
    with serve(_make_app(tmp_path / "t.db")) as instance:
        yield instance


class Captures:
    def __init__(self, root: Path | None, target: Target, test: str):
        self.folder = root / target.name if root else None
        self.test = test

    def __call__(self, page, name: str, whole: bool = True) -> None:
        """A capture of the whole page as it is now, when captures are asked for. In the middle of a drag, only the
        screen (whole=False): a whole-page capture leaves the page scrolled elsewhere under the finger."""
        if self.folder is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", f"{self.test} {name}".lower()).strip("-")
        # In CSS pixels: a long page on a 3x phone would pass the 32,767-pixel limit of a capture.
        page.screenshot(path=str(self.folder / f"{slug}.png"), full_page=whole, scale="css")


@pytest.fixture
def capture(request, target) -> Captures:
    root = os.environ.get("TRI_PLANNER_BROWSER_CAPTURES")
    test = re.sub(r"^test_|\[.*$", "", request.node.name)
    return Captures(Path(root) if root else None, target, test)


def open_page(target: Target, base: str, signed_in: bool = True):
    """A new page on the target device, signed in through the sign-in page unless asked not to."""
    context = target.browser.new_context(timezone_id="UTC", locale="en-US", **target.options)
    context.set_default_timeout(ACTION)
    # A save that re-plans, or the setup's Create my plan, solves weeks before the page comes back.
    context.set_default_navigation_timeout(120_000)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.js_errors = errors
    if signed_in:
        page.goto(f"{base}/sign-in")
        page.fill("input[name=password]", PASSWORD)
        page.press("input[name=password]", "Enter")
        page.wait_for_url(re.compile(r".*/(today|setup.*)$"))
    return page


def close(request, page, capture: Captures) -> None:
    """Closes the page, captured first when its test failed; a script error on any page fails the test."""
    if getattr(request.node, "failed", False):
        try:
            capture(page, "failed")
        except Exception as e:  # noqa: BLE001 - the test's own failure is the one to report
            print(f"no capture of the failure: {e}")
    page.context.close()
    assert not page.js_errors, f"script errors: {page.js_errors}"


@pytest.fixture
def page(request, target, shared, capture):
    """A signed-in page on the shared instance."""
    p = open_page(target, shared.base)
    yield p
    close(request, p, capture)


@pytest.fixture
def own_page(request, target, fresh, capture):
    """A signed-in page on an instance of the test's own."""
    p = open_page(target, fresh.base)
    yield p
    close(request, p, capture)
