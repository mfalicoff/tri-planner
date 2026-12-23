"""Signing in with an identity provider, against a fake one in this process (`fake_provider`). No real provider."""

import base64
import hmac
import json
import logging
import socket
import time
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_provider import CLIENT_SECRET, EMAIL, SUBJECT, FakeProvider, new_key
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import ECKey, OctKey
from signin import PASSWORD

from tri_planner.web import auth as signin
from tri_planner.web import oidc
from tri_planner.web.app import create_app

PUBLIC = "https://tri.example.com"


@pytest.fixture
def provider():
    p = FakeProvider()
    yield p
    p.stop()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """The app started with a server environment, on the same database and session key each time."""
    monkeypatch.setenv("TRI_PLANNER_SESSION_KEY_FILE", str(tmp_path / "key"))
    (tmp_path / "key").write_text("k" * 40)

    def go(env: dict[str, str], password: str | None = PASSWORD) -> TestClient:
        for name in ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "NAME", "ALLOWED_SUBJECTS", "ALLOWED_EMAILS"):
            monkeypatch.delenv(oidc.PREFIX + name, raising=False)
        monkeypatch.delenv(oidc.PUBLIC_URL_ENV, raising=False)
        monkeypatch.delenv(oidc.PASSWORD_ENV, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        app = create_app(tmp_path / "t.db", today=lambda: date(2027, 1, 6))
        app.state.auth.failure_delay = 0
        if password and not app.state.auth.has_password():
            app.state.auth.set_password(password)
            app.state.store.mark_set_up()
        return TestClient(app, base_url=PUBLIC, follow_redirects=False)

    return go


def ask(client, next_path="/season") -> str:
    r = client.post("/sign-in/sso", data={"next": next_path})
    assert r.status_code == 303, r.text
    return r.headers["location"]


def sign_in(client, provider, next_path="/season"):
    return client.get("/sign-in/sso/callback", params=provider.authorize(ask(client, next_path)))


def signed_in(client) -> bool:
    return client.get("/settings").status_code == 200


def refused(client, r, *words: str) -> None:
    assert r.status_code == 403 and 'role="alert"' in r.text, r.text
    for word in words:
        assert word in r.text
    assert signin.COOKIE not in r.cookies and not signed_in(client)


# Who gets in


def test_a_listed_identity_signs_in(start, provider):
    client = start(provider.env())
    assert "Sign in with Fake ID" in client.get("/sign-in").text
    assert provider.requests == []  # nothing is asked of the provider before someone signs in
    r = client.post("/sign-in/sso", data={"next": "/season"})
    asked = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    assert asked["redirect_uri"] == f"{PUBLIC}/sign-in/sso/callback" and asked["scope"] == "openid"
    cookie = r.headers["set-cookie"]
    assert all(word in cookie for word in ("HttpOnly", "SameSite=lax", "Secure", "Path=/sign-in/sso"))
    assert asked["state"] not in cookie and asked["nonce"] not in cookie
    r = client.get("/sign-in/sso/callback", params=provider.authorize(r.headers["location"]))
    assert r.status_code == 303 and r.headers["location"] == "/season"
    session = next(c for c in r.headers.get_list("set-cookie") if c.startswith(signin.COOKIE + "="))
    assert all(word in session for word in ("HttpOnly", "SameSite=lax", "Secure", "Max-Age=2592000"))
    assert signed_in(client)


def test_a_provider_that_only_takes_the_secret_in_the_form(start, provider):
    provider.discovery = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}
    client = start(provider.env())
    assert sign_in(client, provider).status_code == 303 and signed_in(client)


def test_an_identity_not_on_the_list_is_refused(start, provider):
    client = start(provider.env())
    provider.claims = {"sub": "someone-<b>else"}
    r = sign_in(client, provider)
    refused(client, r, "isn&#39;t on this instance&#39;s list", "someone-&lt;b&gt;else")


def test_a_listed_email_signs_in_only_when_verified(start, provider):
    client = start(provider.env(OIDC_ALLOWED_SUBJECTS="", OIDC_ALLOWED_EMAILS="Athlete@Example.com, b@example.com"))
    assert "scope=openid+email" in ask(client) or "scope=openid%20email" in ask(client)
    for claims in (
        {"email": EMAIL, "email_verified": False},
        {"email": EMAIL, "email_verified": "true"},
        {"email": EMAIL, "email_verified": 1},
        {"email": EMAIL},
        {"email_verified": True},
        {"email": [EMAIL], "email_verified": True},
        {"email": "stranger@example.com", "email_verified": True},
        {"email": f"{EMAIL}, stranger@example.com", "email_verified": True},
        {"email": "b@example.com".replace("e.c", "e.\u212a"), "email_verified": True},
        {"sub": EMAIL, "email": "stranger@example.com", "email_verified": True},  # an ID that looks like the address
    ):
        provider.claims = claims
        refused(client, sign_in(client, provider), "isn&#39;t on this instance&#39;s list")
    provider.claims = {"email": "ATHLETE@example.com", "email_verified": True}
    assert sign_in(client, provider).status_code == 303 and signed_in(client)


# The answer: state, nonce, signature and claims


def test_a_wrong_or_replayed_state_is_refused(start, provider):
    client = start(provider.env())
    answer = provider.authorize(ask(client))
    refused(client, client.get("/sign-in/sso/callback", params={**answer, "state": "guessed"}), "ran out")
    # The right state after a wrong one: that sign-in is spent.
    refused(client, client.get("/sign-in/sso/callback", params=answer), "ran out")
    refused(client, client.get("/sign-in/sso/callback", params={"code": "x"}), "ran out")
    assert "/token" not in provider.requests
    # An answer used once doesn't work again, even with its cookie back.
    location = ask(client)
    spent = client.cookies.get(signin.SSO_COOKIE)
    answer = provider.authorize(location)
    assert client.get("/sign-in/sso/callback", params=answer).status_code == 303
    client.cookies.clear()
    client.cookies.set(signin.SSO_COOKIE, spent)
    refused(client, client.get("/sign-in/sso/callback", params=answer), "ran out")


def test_an_answer_works_only_in_the_browser_that_asked(start, provider):
    client = start(provider.env())
    answer = provider.authorize(ask(client))
    with TestClient(client.app, base_url=PUBLIC, follow_redirects=False) as other:
        refused(other, other.get("/sign-in/sso/callback", params=answer), "another browser")
        other.cookies.set(signin.SSO_COOKIE, answer["state"])
        refused(other, other.get("/sign-in/sso/callback", params=answer), "another browser")
        # Nor with a sign-in of its own under way.
        ask(other)
        refused(other, other.get("/sign-in/sso/callback", params=answer), "another browser")


def test_a_sign_in_left_too_long_runs_out(start, provider, monkeypatch):
    client = start(provider.env())
    answer = provider.authorize(ask(client))
    monkeypatch.setattr(oidc, "PENDING_LIFETIME", -1)
    refused(client, client.get("/sign-in/sso/callback", params=answer), "ran out")


def test_pending_sign_ins_are_limited(start, provider, monkeypatch):
    monkeypatch.setattr(oidc, "MAX_PENDING", 3)
    client = start(provider.env())
    for _ in range(5):
        ask(client)
    assert len(client.app.state.auth.sso._pending) == 3
    assert sign_in(client, provider).status_code == 303


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another"},
        {"nonce": None},
        {"nonce": None, "nonce_supported": False},
        {"aud": "another-app"},
        {"aud": ["another-app"]},
        {"aud": None},
        {"aud": ["tri-planner", "another-app"]},  # several, without saying which one it is for
        {"aud": ["tri-planner", "another-app"], "azp": "another-app"},
        {"azp": "another-app"},
        {"iss": "https://another.example.com"},
        {"iss": None},
        {"exp": 1_000_000_000},
        {"exp": None},
        {"exp": "soon"},
        {"iat": 9_999_999_999},
        {"sub": None},
        {"sub": ""},
        {"sub": [SUBJECT]},
        {"at_hash": "wrong"},
    ],
    ids=str,
)
def test_a_token_with_a_wrong_claim_is_refused(start, provider, claims):
    client = start(provider.env())
    provider.claims = claims
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")


def test_only_google_may_leave_https_off_its_issuer(start, provider, monkeypatch):
    client = start(provider.env())
    provider.claims = {"iss": provider.issuer.removeprefix("http://")}
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")
    provider.claims = {"iss": "accounts.google.com"}
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")
    monkeypatch.setattr(oidc, "GOOGLE", provider.issuer)  # the fake provider as Google
    assert sign_in(client, provider).status_code == 303
    client.cookies.clear()
    provider.claims = {"iss": "accounts.google.com.evil.example"}
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")


def test_the_clocks_may_differ_a_little(start, provider):
    client = start(provider.env())
    provider.claims = {"exp": int(time.time()) - 30}
    assert sign_in(client, provider).status_code == 303
    client.cookies.clear()
    provider.claims = {"exp": int(time.time()) - 90}
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")


def _segment(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def test_a_token_not_signed_by_the_provider_is_refused(start, provider):
    client = start(provider.env())
    stranger, right = new_key("one"), provider.sign  # the provider's key ID, another key
    small = ECKey.generate_key("P-256")
    public = provider.key.as_pem(private=False)

    def hs256(key: bytes, **header):  # by hand: joserfc won't sign with a public key either
        def sign(claims):
            signed = f"{_segment({'alg': 'HS256', **header})}.{_segment(claims)}"
            mac = hmac.new(key, signed.encode(), "sha256").digest()
            return f"{signed}.{base64.urlsafe_b64encode(mac).rstrip(b'=').decode()}"

        return sign

    def tampered(claims):
        head, _, signature = right({**claims, "sub": "someone else"}).split(".")
        return f"{head}.{_segment(claims)}.{signature}"

    signers = {
        "another key": lambda c: jwt.encode({"alg": "RS256", "kid": "one"}, c, stranger),
        "a key in the header": lambda c: jwt.encode({"alg": "ES256", "jwk": small.as_dict(private=False)}, c, small),
        "an unknown key": lambda c: jwt.encode({"alg": "RS256", "kid": "two"}, c, new_key("two")),
        "none": lambda c: f"{_segment({'alg': 'none', 'kid': 'one'})}.{_segment(c)}.",
        "None": lambda c: f"{_segment({'alg': 'None', 'kid': 'one'})}.{_segment(c)}.",
        "none, signed": lambda c: f"{_segment({'alg': 'none'})}.{_segment(c)}.{right(c).split('.')[2]}",
        "no signature": lambda c: right(c).rsplit(".", 1)[0] + ".",
        "tampered": tampered,
        "HS256 with the public key": hs256(public, kid="one"),
        "HS256 with the client secret": hs256(CLIENT_SECRET.encode()),
        "not a token": lambda c: "nonsense",
        "nothing": lambda c: None,
    }
    for name, sign in signers.items():
        provider.sign = sign
        r = sign_in(client, provider)
        assert r.status_code == 403, name
        refused(client, r, "couldn&#39;t be checked")
    provider.sign = right
    assert sign_in(client, provider).status_code == 303


def test_a_symmetric_key_the_provider_publishes_is_not_used(start, provider):
    client = start(provider.env())
    shared = OctKey.import_key(b"s" * 32, {"kid": "shared"})
    provider.answers["/jwks"] = (200, {}, {"keys": [shared.as_dict(private=True)]})
    provider.sign = lambda c: jwt.encode({"alg": "HS256", "kid": "shared"}, c, shared, algorithms=["HS256"])
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")


def test_a_replaced_key_is_followed_at_once(start, provider):
    client = start(provider.env())
    assert sign_in(client, provider).status_code == 303
    old, provider.key = provider.key, ECKey.generate_key("P-256", {"kid": "two", "use": "sig"})
    provider.published = [provider.key]
    provider.sign = lambda c: jwt.encode({"alg": "ES256", "kid": "two"}, c, provider.key)
    client.cookies.clear()
    assert sign_in(client, provider).status_code == 303
    client.cookies.clear()
    provider.sign = lambda c: jwt.encode({"alg": "RS256", "kid": "one"}, c, old)
    refused(client, sign_in(client, provider), "couldn&#39;t be checked")


# The provider down, refusing or misbehaving


def test_the_provider_refuses(start, provider):
    client = start(provider.env())
    state = provider.authorize(ask(client))["state"]
    r = client.get(
        "/sign-in/sso/callback",
        params={"error": "access_denied", "error_description": "<b>secret words</b>", "state": state},
    )
    refused(client, r, "Fake ID didn&#39;t sign you in")
    assert "secret words" not in r.text


def test_the_provider_is_down(start, provider, monkeypatch):
    client = start(provider.env())
    answer = provider.authorize(ask(client))
    provider.stop()
    refused(client, client.get("/sign-in/sso/callback", params=answer), "can&#39;t be reached", 'name="password"')
    # Never reached yet: the button says so, and the password still works.
    client = start(provider.env())
    r = client.post("/sign-in/sso", data={"next": "/season"})
    assert r.status_code == 503 and "Fake ID can&#39;t be reached" in r.text
    assert client.post("/sign-in", data={"password": PASSWORD}).status_code == 303 and signed_in(client)


def test_a_provider_that_does_not_answer_is_asked_again_only_after_a_while(start, provider, monkeypatch):
    client = start(provider.env())
    right = provider.answers
    provider.answers = {"/.well-known/openid-configuration": (500, {}, {})}
    for _ in range(3):
        assert client.post("/sign-in/sso").status_code == 503
    assert len(provider.requests) == 1
    provider.answers = right
    monkeypatch.setattr(oidc, "RETRY_AFTER", 0)
    assert sign_in(client, provider).status_code == 303


@pytest.mark.parametrize(
    "answer",
    [
        (302, {"Location": "/elsewhere"}, {}),
        (200, {}, b"x" * (oidc.MAX_BYTES + 1)),
        (200, {}, b"<html>not json"),
        (200, {}, []),
        (200, {}, {"issuer": "https://another.example.com"}),
        (404, {}, {}),
    ],
    ids=["redirect", "too long", "not JSON", "a list", "another issuer", "missing"],
)
def test_a_configuration_that_is_not_right_is_not_used(start, provider, answer):
    client = start(provider.env())
    provider.answers["/.well-known/openid-configuration"] = answer
    assert client.post("/sign-in/sso").status_code == 503
    assert "/elsewhere" not in provider.requests


def test_an_answer_that_trickles_in_is_given_up(start, provider, monkeypatch):
    monkeypatch.setattr(oidc, "MAX_SECONDS", -1)
    assert start(provider.env()).post("/sign-in/sso").status_code == 503


@pytest.mark.parametrize("endpoint", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
@pytest.mark.parametrize("url", ["http://provider.example.com/x", "http://localhost@evil.example/x", "ftp://x/y", None])
def test_the_provider_s_addresses_must_be_https(start, provider, endpoint, url):
    provider.discovery = {endpoint: url}
    assert start(provider.env()).post("/sign-in/sso").status_code == 503


@pytest.mark.parametrize("path", ["/token", "/jwks"])
def test_redirects_are_not_followed_with_a_code_or_for_keys(start, provider, path):
    client = start(provider.env())
    provider.answers[path] = (307, {"Location": f"{provider.issuer}/elsewhere"}, {})
    refused(client, sign_in(client, provider), "can&#39;t be reached")
    assert "/elsewhere" not in provider.requests


def test_a_wrong_client_secret_is_named_in_the_log_and_nothing_secret_is(start, provider, caplog):
    caplog.set_level(logging.DEBUG)
    env = provider.env(OIDC_CLIENT_SECRET="another-synthetic-secret")
    client = start(env)
    answer = provider.authorize(ask(client))
    refused(client, client.get("/sign-in/sso/callback", params=answer), "couldn&#39;t be checked")
    assert "invalid_client" in caplog.text
    client = start(provider.env())
    provider.claims = {"sub": "stranger-0002"}
    refused(client, sign_in(client, provider))
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("tri_planner"))
    everything = caplog.text
    for secret in (CLIENT_SECRET, "another-synthetic-secret", "synthetic-access"):
        assert secret not in everything
    for private in (answer["code"], answer["state"], "stranger-0002"):
        assert private not in ours
    assert CLIENT_SECRET not in repr(client.app.state.auth.sso.config)


def test_nothing_from_the_provider_is_stored(start, provider):
    client = start(provider.env())
    assert sign_in(client, provider).status_code == 303
    dump = "\n".join(client.app.state.store.db.iterdump())
    for word in (SUBJECT, CLIENT_SECRET, "synthetic-access", provider.issuer):
        assert word not in dump
    payload = client.cookies.get(signin.COOKIE).split(".")[0]
    assert set(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))) == {"p", "sso"}


# Where it leads


@pytest.mark.parametrize(
    "target", ["https://evil.example/", "//evil.example/", "/\\evil.example", "season", "javascript:alert(1)"]
)
def test_it_only_returns_to_this_site(start, provider, target):
    client = start(provider.env())
    assert sign_in(client, provider, target).headers["location"] == "/"
    # Nor does an address added to the answer count.
    client.cookies.clear()
    answer = {**provider.authorize(ask(client)), "next": target}
    assert client.get("/sign-in/sso/callback", params=answer).headers["location"] == "/season"


def test_another_site_cannot_start_a_sign_in(start, provider):
    client = start(provider.env())
    r = client.post("/sign-in/sso", headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403 and provider.requests == []
    assert client.get("/sign-in/sso").status_code == 405


# Sessions


def test_changing_the_list_or_turning_it_off_ends_its_sessions(start, provider):
    client = start(provider.env())
    sign_in(client, provider)
    cookie = client.cookies.get(signin.COOKIE)

    def still(env) -> bool:
        c = start(env)
        c.cookies.set(signin.COOKIE, cookie)
        return signed_in(c)

    assert still(provider.env())
    assert still(provider.env(OIDC_CLIENT_SECRET="rotated"))
    assert not still(provider.env(OIDC_ALLOWED_SUBJECTS="someone-else"))
    assert not still(provider.env(OIDC_ALLOWED_SUBJECTS=f"{SUBJECT},someone-else"))
    assert not still(provider.env(OIDC_ALLOWED_EMAILS=EMAIL))
    assert not still(provider.env(OIDC_ALLOWED_SUBJECTS=""))
    assert not still(provider.env(OIDC_ISSUER="https://another.example.com"))
    assert not still({})


def test_a_new_password_ends_its_sessions_too_and_signing_out_does(start, provider):
    client = start(provider.env())
    sign_in(client, provider)
    client.app.state.auth.set_password("another synthetic password")
    assert not signed_in(client)
    sign_in(client, provider)
    assert signed_in(client)
    client.post("/sign-out")
    assert not signed_in(client)


# The password


def test_the_password_can_be_turned_off_only_with_a_provider(start, provider):
    client = start(provider.env())
    client.post("/sign-in", data={"password": PASSWORD})
    cookie = client.cookies.get(signin.COOKIE)
    client = start(provider.env(PASSWORD_SIGN_IN="0"))
    assert 'name="password"' not in client.get("/sign-in").text
    refused(client, client.post("/sign-in", data={"password": PASSWORD}), "Password sign-in is off")
    client.cookies.set(signin.COOKIE, cookie)
    assert not signed_in(client)  # a session from the password ends with it
    client.cookies.clear()
    assert sign_in(client, provider).status_code == 303 and signed_in(client)
    # Not set up, or not properly: the password stays on, and the page says what is missing.
    for env in ({oidc.PASSWORD_ENV: "0"}, provider.env(PASSWORD_SIGN_IN="0", OIDC_ALLOWED_SUBJECTS=" , ")):
        client = start(env)
        assert "Single sign-on is off" in client.get("/sign-in").text
        assert client.post("/sign-in", data={"password": PASSWORD}).status_code == 303 and signed_in(client)


def test_set_password_works_and_says_when_it_is_not_used(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setenv("TRI_PLANNER_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv(oidc.PASSWORD_ENV, "0")
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert signin.set_password_command(["--stdin"]) == 0
    assert "remove TRI_PLANNER_PASSWORD_SIGN_IN" in capsys.readouterr().out


# First run


def test_a_new_instance_with_a_provider_is_not_open(start, provider):
    client = start(provider.env(), password=None)
    for path in ("/", "/setup", "/setup/1", "/setup/summary"):
        assert client.get(path).headers["location"].startswith("/sign-in"), path
    assert client.post("/setup/summary", data={"password": "a stranger's password"}).status_code == 303
    assert not client.app.state.auth.has_password()
    page = client.get("/sign-in").text
    assert "Sign in with Fake ID" in page and 'name="password"' not in page
    assert client.post("/sign-in", data={"password": ""}).status_code == 409
    assert sign_in(client, provider, "/").status_code == 303
    assert client.get("/setup/1").status_code == 200
    # The setup asks for a password, as the way in when the provider is down…
    assert 'name="password"' in client.get("/setup/summary").text
    # …unless password sign-in is off.
    client = start(provider.env(PASSWORD_SIGN_IN="0"), password=None)
    assert sign_in(client, provider, "/").status_code == 303
    assert 'name="password"' not in client.get("/setup/summary").text


def test_a_new_instance_with_a_provider_set_up_wrong_is_not_open_either(start, provider):
    client = start(provider.env(OIDC_ALLOWED_SUBJECTS=""), password=None)
    assert client.get("/setup/1").headers["location"].startswith("/sign-in")
    page = client.get("/sign-in").text
    assert "nobody is listed" in page and "Run tri-planner set-password" in page
    assert client.post("/sign-in/sso").headers["location"] == "/sign-in"
    assert client.get("/sign-in/sso/callback?code=x&state=y").headers["location"] == "/sign-in"


# The server's settings


@pytest.mark.parametrize(
    "changes, words",
    [
        ({"OIDC_ISSUER": ""}, "TRI_PLANNER_OIDC_ISSUER is not set"),
        ({"OIDC_ISSUER": "http://provider.example.com"}, "https://"),
        ({"OIDC_ISSUER": "http://127.0.0.1.evil.example"}, "https://"),
        ({"OIDC_CLIENT_ID": " "}, "TRI_PLANNER_OIDC_CLIENT_ID is not set"),
        ({"OIDC_CLIENT_SECRET": ""}, "TRI_PLANNER_OIDC_CLIENT_SECRET is not set"),
        ({"OIDC_CLIENT_SECRET": "", "OIDC_CLIENT_SECRET_FILE": "/does/not/exist"}, "can't be read"),
        ({"OIDC_ALLOWED_SUBJECTS": ","}, "nobody is listed"),
        ({"PUBLIC_URL": ""}, "TRI_PLANNER_PUBLIC_URL is not set"),
        ({"PUBLIC_URL": "http://tri.example.com"}, "https://"),
        ({"PUBLIC_URL": "https://tri.example.com/app"}, "without a path"),
    ],
)
def test_an_incomplete_setup_is_off_and_says_why(provider, changes, words):
    with pytest.raises(oidc.ConfigError, match=words):
        oidc.from_env(provider.env(**changes))


def test_the_settings(provider, tmp_path):
    assert oidc.from_env({}) is None and oidc.from_env({"TRI_PLANNER_OIDC_ISSUER": ""}) is None
    secret = tmp_path / "secret"
    secret.write_text("from a file\n")
    env = provider.env(OIDC_CLIENT_SECRET="", OIDC_CLIENT_SECRET_FILE=str(secret), PUBLIC_URL=PUBLIC + "/")
    config = oidc.from_env({**env, "TRI_PLANNER_OIDC_NAME": "", "TRI_PLANNER_OIDC_ISSUER": "https://id.example.com/a/"})
    assert config.client_secret == "from a file" and config.name == "id.example.com"
    assert config.redirect_uri == f"{PUBLIC}/sign-in/sso/callback" and config.issuer == "https://id.example.com/a/"


def test_without_a_provider_nothing_changes(start, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("a network request")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    client = start({})
    page = client.get("/sign-in").text
    assert "sso" not in page.lower() and "banner" not in page
    assert client.post("/sign-in", data={"password": PASSWORD}).status_code == 303 and signed_in(client)
    assert client.app.state.auth.session_cookie().count(".") == 2
    client = start({}, password=None)
    assert client.app.state.auth.sso is None and client.app.state.auth.sso_problem is None


def test_endpoints_with_their_own_token_stay_as_they_are(start, provider):
    client = start(provider.env(PASSWORD_SIGN_IN="0"))
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/cal/wrong.ics").status_code == 404
    assert client.post("/api/health", json={}).status_code == 401
    assert client.get("/api/jobs").status_code == 401
