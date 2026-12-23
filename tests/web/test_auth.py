import io
import stat
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer
from signin import PASSWORD, sign_in

from tri_planner.storage.store import Store
from tri_planner.web import auth as signin
from tri_planner.web.app import create_app

ROOT = Path(__file__).parents[2]


def make_client(tmp_path, **kwargs) -> TestClient:
    app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 6), **kwargs)
    app.state.auth.failure_delay = 0
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        c.app.state.auth.set_password(PASSWORD)
        yield c


def test_pages_and_forms_need_a_session(client):
    for path in ("/", "/season", "/settings", "/week/2027-01-04"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303, path
        assert r.headers["location"].startswith("/sign-in"), path
    assert client.get("/season", follow_redirects=False).headers["location"] == "/sign-in?next=%2Fseason"
    r = client.post(
        "/week/2027-01-11/blocked/add", data={"weekday": "6", "start": "7:00", "end": "9:00"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/sign-in")
    assert client.app.state.store.edits(date(2027, 1, 11)).blocked == []
    assert client.get("/api/jobs").status_code == 401
    assert client.post("/api/jobs/garmin/run").status_code == 401


def test_healthz_and_the_sign_in_page_stay_open(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    r = client.get("/sign-in")
    assert r.status_code == 200 and "This instance is private." in r.text
    assert "That password isn&#39;t right." not in r.text
    assert client.get("/static/tokens.css").status_code == 200


def test_a_wrong_password_is_refused(client):
    r = client.post("/sign-in", data={"password": "not the password"}, follow_redirects=False)
    assert r.status_code == 401 and "That password isn&#39;t right." in r.text
    assert "not the password" not in r.text and 'value=""' in r.text
    assert 'aria-invalid="true"' in r.text
    assert signin.COOKIE not in r.cookies
    assert client.get("/season", follow_redirects=False).status_code == 303


def test_signing_in_sets_a_30_day_cookie_and_returns_to_the_page(client):
    r = client.post("/sign-in", data={"password": PASSWORD, "next": "/season"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/season"
    cookie = r.headers["set-cookie"]
    assert "Max-Age=2592000" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert client.get("/season").status_code == 200
    # Already signed in: the sign-in page goes straight on.
    assert client.get("/sign-in?next=/settings", follow_redirects=False).headers["location"] == "/settings"


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil.example", "season"])
def test_sign_in_only_returns_to_this_site(client, target):
    r = client.post("/sign-in", data={"password": PASSWORD, "next": target}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_a_forged_or_expired_cookie_is_refused(client, monkeypatch):
    client.cookies.set(signin.COOKIE, URLSafeTimedSerializer(b"x" * 32, salt="tri-planner-session").dumps({"p": ""}))
    assert client.get("/season", follow_redirects=False).status_code == 303
    client.cookies.clear()
    sign_in(client)
    assert client.get("/season").status_code == 200
    monkeypatch.setattr(signin, "SESSION_LIFETIME", timedelta(seconds=-1))  # every cookie is past its age
    assert client.get("/season", follow_redirects=False).status_code == 303


def test_changing_the_password_signs_every_browser_out(client):
    sign_in(client)
    client.app.state.auth.set_password("another synthetic password")
    assert client.get("/season", follow_redirects=False).status_code == 303


def test_signing_out(client):
    sign_in(client)
    r = client.post("/sign-out", follow_redirects=False)
    assert r.headers["location"] == "/sign-in"
    assert client.get("/season", follow_redirects=False).status_code == 303


def test_without_a_password_nobody_can_sign_in(tmp_path):
    with make_client(tmp_path) as c:
        # Pages lead to the setup, whose last step sets the password.
        r = c.get("/season", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup"
        assert "tri-planner set-password" in c.get("/sign-in").text
        r = c.post("/sign-in", data={"password": ""})
        assert r.status_code == 409 and "tri-planner set-password" in r.text


def test_the_password_is_stored_as_an_argon2_hash(client):
    stored = client.app.state.store.password_hash()
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    with pytest.raises(ValueError, match="12 characters"):
        client.app.state.auth.set_password("too short")


def test_cross_site_form_posts_are_refused(client):
    sign_in(client)
    form = {"weekday": "6", "start": "7:00", "end": "9:00"}
    for headers in (
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"origin": "https://evil.example"},
        {"origin": "null"},
    ):
        r = client.post("/week/2027-01-11/blocked/add", data=form, headers=headers)
        assert r.status_code == 403, headers
    assert client.app.state.store.edits(date(2027, 1, 11)).blocked == []
    # The same site, by either header, goes through.
    r = client.post("/week/2027-01-11/blocked/add", data=form, headers={"sec-fetch-site": "same-origin"})
    assert r.status_code == 200
    r = client.post("/week/2027-01-11/blocked/add", data=form, headers={"origin": "http://testserver"})
    assert r.status_code == 200
    # Signing in from another site is refused too.
    r = client.post("/sign-in", data={"password": PASSWORD}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403


def test_the_proxy_header_is_trusted_only_when_enabled(tmp_path):
    with make_client(tmp_path) as c:
        assert c.get("/season", headers={"Remote-User": "athlete"}, follow_redirects=False).status_code == 303
    with make_client(tmp_path, trusted_user_header="Remote-User") as c:
        assert c.get("/season", headers={"Remote-User": "athlete"}).status_code == 200
        assert c.get("/season", headers={"Remote-User": " "}, follow_redirects=False).status_code == 303
        assert c.get("/season", follow_redirects=False).status_code == 303
        assert c.get("/season", headers={"X-Other": "athlete"}, follow_redirects=False).status_code == 303


def test_the_proxy_header_follows_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TRI_PLANNER_TRUSTED_USER_HEADER", "X-Auth-User")
    with make_client(tmp_path) as c:
        assert c.get("/season", headers={"X-Auth-User": "athlete"}).status_code == 200


def test_the_session_key_is_a_private_file_next_to_the_database(tmp_path, monkeypatch):
    monkeypatch.delenv("TRI_PLANNER_SESSION_KEY_FILE", raising=False)
    key = signin.session_key(tmp_path / "db" / "t.db")
    path = tmp_path / "db" / "session.key"
    assert len(key) >= 32 and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert signin.session_key(tmp_path / "db" / "t.db") == key
    other = tmp_path / "key"
    other.write_text("k" * 40)
    monkeypatch.setenv("TRI_PLANNER_SESSION_KEY_FILE", str(other))
    assert signin.session_key(tmp_path / "db" / "t.db") == b"k" * 40


def test_set_password_command(tmp_path, monkeypatch, capsys):
    db = tmp_path / "t.db"
    monkeypatch.setenv("TRI_PLANNER_DB", str(db))
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert signin.set_password_command(["--stdin"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("a synthetic password\n"))
    assert signin.set_password_command(["--stdin"]) == 0
    store = Store(db)
    assert signin.Auth(store, b"k" * 32).check_password("a synthetic password")
    store.close()


def test_the_app_stylesheet_is_the_design_system():
    static = ROOT / "src" / "tri_planner" / "static"
    design = ROOT / "docs" / "design"
    assert (static / "tokens.css").read_bytes() == (design / "tokens.css").read_bytes()
    assert (static / "fonts" / "InterVariable.woff2").read_bytes() == (
        design / "fonts" / "InterVariable.woff2"
    ).read_bytes()
